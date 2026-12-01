# -*- coding: utf-8 -*-
"""多倉位組合引擎（G1L、V2X、V2XTP 共用）：一個帳戶同時持有多個幣，共用同一份資金。
引擎本身不寫死策略：進場訊號、濾網、倉位大小的風險基準、時間停損、半倉停利都由
策略模組（strategies/g1l_keltner.py、strategies/v2x_ens.py）和 state["params"] 決定，
引擎只負責「持倉管理」：待成交單在下一根開盤成交、盤中止損／保本／半倉停利、資金費、
收盤訊號、資金曲線。G1L 走預設參數時，行為和改版前完全一樣（有黃金對照測試守著）。
沿用 engine.py 的共用規則：只在 K 線收盤後判斷訊號、下一根開盤成交、不偷看未來；
同一根 K 線內止損優先；手續費每邊 0.05%、滑價每邊 0.01%；資金費照 OKX 公開實際費率；
+1R 後止損移到保本 +0.14%（只收緊，同一根只移止損、下一根才檢查保本止損）；
跳空越過止損用開盤價成交。狀態全存 JSON，逐根處理，重複執行不重複開單。
positions 是 {持倉鍵: 持倉}：G1L 的鍵就是幣名；多切法（V2X）的鍵是「幣@切法」
（例如 ETH@04），同一幣在不同切法下是不同子倉。pending 是 {持倉鍵: 待成交單}。
"""
from engine import (INITIAL_EQUITY, effective_price, calc_fee, breakeven_stop,
                    funding_pnl, settlement_times_between)
from strategies import load_strategy
from strategies.g1l_keltner import (keltner_bands, stop_atr, btc_filter_ok,
                                    turnover_rank, position_qty, last_funding_rate)
import strategies.g1l_keltner as _g1l

BAR_MS = 12 * 3600000  # 12H
DAY_MS = 86400000  # 1 天（日 K 長度）：日 K 開盤時間 + 1 天才是它的收盤時間


def _key(coin, slice_label):
    """持倉鍵：沒切法就是幣名（G1L），有切法是「幣@切法」（V2X）。"""
    return f"{coin}@{slice_label}" if slice_label else coin


def _coin_of(key):
    return key.split("@")[0]


def _slice_of(key):
    return key.split("@")[1] if "@" in key else ""


def new_portfolio_account(cfg):
    strat = load_strategy(cfg.get("strategy", "g1l_keltner"))
    params = dict(getattr(strat, "DEFAULT_PARAMS", {}))
    params.update(cfg.get("params", {}))
    return {
        "id": cfg["id"], "kind": "portfolio", "strategy": cfg["strategy"],
        "symbol": cfg.get("symbol", "多幣組合"), "timeframe": cfg.get("timeframe", "12H"),
        "params": params,
        "equity": INITIAL_EQUITY, "initial_equity": INITIAL_EQUITY,
        "positions": {}, "trades": [], "equity_curve": [],
        "peak_equity": INITIAL_EQUITY, "max_drawdown_pct": 0.0,
        "last_processed_ts": None, "pending": {},
        "ctx": {},
        # 網站顯示用：上一輪的濾網狀態、前 30 名幣池、抓不到的幣
        "filter_on": False, "top30": [], "skipped_coins": [],
        "universe": list(cfg.get("coins", [])),
    }


def _close_pos(state, key, exit_price_raw, exit_ts, exit_reason):
    """平掉某個持倉鍵的多單：算有效價、手續費、損益，寫一筆交易紀錄（含 coin、slice），
    回傳淨損益。進場手續費已在開倉時從 equity 扣掉；資金費已在持倉期間逐根加進 equity，
    這裡只加 gross - exit_fee（不再重複加）。"""
    pos = state["positions"].pop(key)
    coin = pos.get("coin", _coin_of(key))
    exit_price = effective_price(exit_price_raw, buy=False)  # 平多單是賣出
    qty = pos["qty"]
    gross = (exit_price - pos["entry_price"]) * qty
    exit_fee = calc_fee(qty * exit_price)
    funding = pos.get("funding_total", 0.0)
    net = gross - pos.get("entry_fee", 0.0) - exit_fee + funding
    state["equity"] += gross - exit_fee
    r = pos.get("r", 0.0) or 0.0
    risk_amt = qty * r
    trade = {
        "coin": coin, "entry_ts": pos["entry_ts"], "exit_ts": exit_ts,
        "direction": "long",
        "entry_price": pos["entry_price"], "exit_price": exit_price,
        "qty": qty, "gross_pnl": round(gross, 6),
        "fee": round(pos.get("entry_fee", 0.0) + exit_fee, 6),
        "funding": round(funding, 6),
        "net_pnl": round(net, 6),
        "r_multiple": round(net / risk_amt, 4) if risk_amt > 0 else 0.0,
        "exit_reason": exit_reason,
        "holding_hours": round((exit_ts - pos["entry_ts"]) / 3600000.0, 2),
    }
    if pos.get("slice"):
        trade["slice"] = pos["slice"]
    state["trades"].append(trade)
    return trade


def _partial_close(state, key, tp_price_raw, bar_ts):
    """半倉停利（只有 V2XTP）：在 5R 這個價格平掉這個子倉的一半數量（模擬限價成交，
    一樣算手續費和滑價），剩下一半繼續持有。進場費和資金費累計按一半分攤。
    每個子倉只會半倉停利一次（由 partial_tp_done 守著）。"""
    pos = state["positions"][key]
    coin = pos.get("coin", _coin_of(key))
    exit_price = effective_price(tp_price_raw, buy=False)
    half_qty = pos["qty"] / 2.0
    gross = (exit_price - pos["entry_price"]) * half_qty
    exit_fee = calc_fee(half_qty * exit_price)
    entry_fee_half = pos.get("entry_fee", 0.0) / 2.0
    funding_half = pos.get("funding_total", 0.0) / 2.0
    net = gross - entry_fee_half - exit_fee + funding_half
    state["equity"] += gross - exit_fee
    r = pos.get("r", 0.0) or 0.0
    risk_amt = half_qty * r
    trade = {
        "coin": coin, "entry_ts": pos["entry_ts"], "exit_ts": bar_ts,
        "direction": "long",
        "entry_price": pos["entry_price"], "exit_price": exit_price,
        "qty": half_qty, "gross_pnl": round(gross, 6),
        "fee": round(entry_fee_half + exit_fee, 6),
        "funding": round(funding_half, 6),
        "net_pnl": round(net, 6),
        "r_multiple": round(net / risk_amt, 4) if risk_amt > 0 else 0.0,
        "exit_reason": "半倉停利",
        "holding_hours": round((bar_ts - pos["entry_ts"]) / 3600000.0, 2),
        "partial_tp": True,
    }
    if pos.get("slice"):
        trade["slice"] = pos["slice"]
    state["trades"].append(trade)
    pos["qty"] = pos["qty"] - half_qty
    pos["notional"] = round(pos["qty"] * pos["entry_price"], 2)
    pos["entry_fee"] = pos.get("entry_fee", 0.0) - entry_fee_half
    pos["funding_total"] = pos.get("funding_total", 0.0) - funding_half
    pos["partial_tp_done"] = True
    return trade


def _open_pos(state, key, coin, slice_label, open_raw, bar_ts, stop_distance, reason, qty):
    """在開盤價做多：數量由呼叫端算好傳進來（風險基準與除數由策略參數決定）。
    回傳新持倉，數量 <=0 回傳 None。
    只有用得到的策略才會在持倉上多記欄位：slice（多切法）、bars_held / saw_1r_close
    （時間停損）、partial_tp_done（半倉停利）。G1L 不用這些，持倉格式和改版前一樣。"""
    if qty <= 0:
        return None
    entry_price = effective_price(open_raw, buy=True)
    entry_fee = calc_fee(qty * entry_price)
    state["equity"] -= entry_fee
    params = state["params"]
    pos = {
        "coin": coin, "direction": "long", "entry_price": entry_price,
        "entry_ts": bar_ts, "qty": qty, "notional": round(qty * entry_price, 2),
        "initial_stop": open_raw - stop_distance, "stop_price": open_raw - stop_distance,
        "r": stop_distance, "breakeven_active": False,
        "funding_total": 0.0, "entry_fee": entry_fee, "entry_reason": reason,
    }
    if slice_label:
        pos["slice"] = slice_label
    if params.get("time_stop_bars") is not None:
        pos["bars_held"] = 0
        pos["saw_1r_close"] = False
    if params.get("partial_tp_r") is not None:
        pos["partial_tp_done"] = False
    state["positions"][key] = pos
    return pos


def _latest_price_at_open(key, bar_by_coin, hist):
    """這個持倉鍵在「這根開盤那一刻」的最新價格，優先順序：
    1) 這根該鍵的 K 線開盤價；2) 同幣、其他切法在這根開盤的 K 線開盤價
    （12H K 的開盤價就是那一小時 1H K 的開盤價，同幣、同小時價格一樣，所以
    在 04 切法那根開盤時，@00 子倉的最新價就是 @04 那根的開盤價）；
    3) 該持倉最近一根已收盤 K 線的收盤價。都拿不到才回傳 None（呼叫端再用進場價，
    那時浮動損益仍是 0，但只有完全沒 K 線資料時才會發生）。
    絕對不用進場價當「最新價」：進場價會把浮動盈虧算成 0，讓總權益和總名目都錯。"""
    bar = bar_by_coin.get(key)
    if bar is not None:
        return float(bar["open"])
    coin = _coin_of(key)
    for other_key, other_bar in bar_by_coin.items():
        if _coin_of(other_key) == coin:
            return float(other_bar["open"])
    cs = (hist or {}).get(key)
    if cs:
        return float(cs[-1]["close"])
    return None


def _total_notional_at_open(state, bar_by_coin, hist=None):
    """現有持倉在「這根 K 線開盤那一刻最新價格」的總名目價值（槓桿上限檢查用）。
    每個持倉都用當下最新價（見 _latest_price_at_open），不是進場價。
    hist 是到這根為止的各持倉鍵 K 線（拿不到其他切法開盤價時，退回最近收盤價用）。"""
    total = 0.0
    for key, pos in state["positions"].items():
        price = _latest_price_at_open(key, bar_by_coin, hist)
        if price is None:
            price = pos["entry_price"]
        total += pos["qty"] * price
    return total


def _total_equity_at_open(state, bar_by_coin, hist=None):
    """總權益（跟網站顯示同一套）：已實現權益 + 以這根開盤那一刻最新價格計算的浮動損益。
    進場檢查 1.5 倍槓桿上限時，分母用這個；V2X 的每筆風險（權益 × 0.5% ÷ 3）也用這個。
    每個持倉都用當下最新價（見 _latest_price_at_open），不是進場價。
    hist 是到這根為止的各持倉鍵 K 線（拿不到其他切法開盤價時，退回最近收盤價用）。
    單一切法（G1L）時，每個持倉鍵這根都有自己的 K 線，走第 1 條路，和改版前完全一樣。"""
    total = state["equity"]
    for key, pos in state["positions"].items():
        price = _latest_price_at_open(key, bar_by_coin, hist)
        if price is None:
            price = pos["entry_price"]
        total += pos["qty"] * (price - pos["entry_price"])
    return total


def calc_total_leverage(state, mark_prices):
    """當前總槓桿 = 所有持倉總名目價值（以標記價計）÷ 總權益（現金 + 未實現損益）。
    沒有持倉回傳 0。mark_prices 以幣名為鍵。"""
    if not state["positions"]:
        return 0.0
    equity = state["equity"]
    total = 0.0
    for key, pos in state["positions"].items():
        mp = mark_prices.get(pos.get("coin", key))
        if mp is None:
            mp = pos["entry_price"]
        total += pos["qty"] * mp
        equity += (mp - pos["entry_price"]) * pos["qty"]
    if equity <= 0:
        return 0.0
    return round(total / equity, 4)


def calc_portfolio_stats(state, mark_prices):
    """績效統計（跟 engine.calc_stats 同一套算法，只是持倉是多個幣）。
    mark_prices 以幣名為鍵。"""
    trades = state.get("trades", [])
    curve = state.get("equity_curve", [])
    initial = state.get("initial_equity", INITIAL_EQUITY)
    equity = state["equity"]
    unreal = 0.0
    for key, pos in state.get("positions", {}).items():
        mp = mark_prices.get(pos.get("coin", key))
        if mp is not None:
            unreal += (mp - pos["entry_price"]) * pos["qty"]
    equity = state["equity"] + unreal
    wins = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] < 0]
    gross_profit = sum(t["net_pnl"] for t in wins)
    gross_loss = abs(sum(t["net_pnl"] for t in losses))
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (round(gross_profit, 2) if gross_profit > 0 else 0.0)
    avg_net = round(sum(t["net_pnl"] for t in trades) / len(trades), 2) if trades else 0.0
    avg_gross = round(sum(t["gross_pnl"] for t in trades) / len(trades), 2) if trades else 0.0
    avg_hold = round(sum(t["holding_hours"] for t in trades) / len(trades), 2) if trades else 0.0
    return {
        "equity": round(equity, 2),
        "peak_equity": round(state.get("peak_equity", initial), 2),
        "total_return_pct": round((equity - initial) / initial * 100, 2),
        "win_rate": round(len(wins) / len(trades) * 100, 1) if trades else 0.0,
        "profit_factor": pf,
        "max_drawdown_pct": round(state.get("max_drawdown_pct", 0.0), 2),
        "trades_count": len(trades),
        "avg_net_pnl": avg_net, "avg_gross_pnl": avg_gross,
        "avg_holding_hours": avg_hold,
        "unrealized_pnl": round(unreal, 2),
        "wins": len(wins), "losses": len(losses),
        "total_leverage": calc_total_leverage(state, mark_prices),
        "positions_count": len(state.get("positions", {})),
    }


def _append_curve(state, bar_ts, hist):
    """這根 12H 收盤時的資金（現金 + 未實現損益），並逐根更新歷史最高資金與最大回撤
    （存在 state，不受資金曲線抽樣影響）。
    未實現損益用每個持倉「到這根為止最新一根 K 線的收盤價」算：多切法時，某個切法的持倉
    在別的切法收盤那根沒有新 K 線，就用它自己上一根的收盤價（不會忽有忽無）。
    單一切法（G1L）時，最新一根就是這根收盤價，和改版前算出來完全一樣。"""
    equity = state["equity"]
    for key, pos in state["positions"].items():
        cs = hist.get(key)
        if cs:
            c = float(cs[-1]["close"])
            equity += (c - pos["entry_price"]) * pos["qty"]
    equity = round(equity, 2)
    state["equity_curve"].append({"ts": int(bar_ts), "equity": equity})
    peak = max(state.get("peak_equity", state.get("initial_equity", INITIAL_EQUITY)), equity)
    state["peak_equity"] = peak
    if peak > 0:
        dd = (peak - equity) / peak * 100
        state["max_drawdown_pct"] = round(max(state.get("max_drawdown_pct", 0.0), dd), 2)


def process_new_bars(state, candles_by_coin, btc_daily_candles, funding_maps=None,
                     eth_daily_candles=None, turnover_hist=None, strat=None):
    """逐根處理新的 12H K 線（多倉位組合引擎，G1L 與 V2X 共用）。
    candles_by_coin：{持倉鍵: 依 ts 遞增的已收盤 K 線}；btc_daily_candles：BTC 已收盤日線；
    eth_daily_candles：ETH 已收盤日線（只有 V2X 會傳，用來算山寨季濾網；不傳就沒有
    山寨季濾網、也不寫 altseason_on / funding_status）。
    funding_maps：{幣: {fundingTime_ms: rate}}，沒有就當 0。
    turnover_hist：算成交額排名用的 K 線（{幣: K 線}）；不傳就用 candles_by_coin。
    strat：策略模組（預設 G1L）。引擎透過它問進場訊號（entry_signal）、進場濾網
    （entry_filters_ok）、出場原因寫法（trade_exit_reason / mid_break_reason）。
    只處理 ts > last_processed_ts 的新 K 線；第一次執行時只處理最新一根
    （之前的是暖機歷史，不灌交易紀錄）。重複執行同一批 K 線不會重複開單。
    每根的順序：1) 上一根收盤訊號的待成交單在這根開盤成交（先出場、再按成交額順序進場，
    進場前檢查 1.5 倍槓桿上限，分母是已實現權益 + 以開盤價計的浮動損益；這根沒該持倉鍵 K 線的單
    留到下一根再試，不作廢）；2) 盤中止損 / 保本 / 半倉停利（止損優先，同一根同時碰到停損
    和 5R 先算停損）；3) 資金費；4) 收盤訊號（跌破中軌 → 待出場；進場訊號 + 濾網開 +
    前 30 名 → 待進場，按成交額排序記錄；這根剛止損出場的持倉鍵，收盤訊號階段完全跳過，
    下一根起才可以再依規則判斷；時間停損在這裡判斷：進場起 10 根內沒有任何收盤 ≥ 進場價
    +1R，就在第 10 根收盤後掛出場單）；5) 資金曲線。"""
    strat = strat or _g1l
    funding_maps = funding_maps or {}
    params = state["params"]
    ema_p = int(params.get("ema_period", 15))
    atr_p = int(params.get("atr_period", 20))
    atr_s = int(params.get("atr_stop_period", 14))
    ch_mult = float(params.get("channel_mult", 2.5))
    st_mult = float(params.get("stop_mult", 2.5))
    max_lev = float(params.get("max_leverage", 1.5))
    top_n = int(params.get("universe_top_n", 30))
    turnover_days = int(params.get("turnover_days", 30))
    risk_pct = float(params.get("risk_pct", 0.005))
    risk_divisor = float(params.get("risk_divisor", 1) or 1)
    risk_base_name = params.get("risk_base", "realized")
    time_stop_bars = params.get("time_stop_bars")
    if time_stop_bars is not None:
        time_stop_bars = int(time_stop_bars)
    partial_tp_r = params.get("partial_tp_r")
    if partial_tp_r is not None:
        partial_tp_r = float(partial_tp_r)

    # 所有持倉鍵的新 K 線時間戳（遞增）；第一次只取最新一根
    all_ts = sorted({int(c["ts"]) for cs in candles_by_coin.values() for c in cs})
    if not all_ts:
        return state
    if state["last_processed_ts"] is None:
        new_ts_list = [all_ts[-1]]
    else:
        new_ts_list = [t for t in all_ts if t > state["last_processed_ts"]]
    if not new_ts_list:
        return state

    for bar_ts in new_ts_list:
        bar_close_ts = bar_ts + BAR_MS
        # 這根各持倉鍵的 K 線（到這根為止的歷史，含這根）
        hist = {}
        bar_by_coin = {}
        for key, cs in candles_by_coin.items():
            up_to = [c for c in cs if int(c["ts"]) <= bar_ts]
            if up_to:
                hist[key] = up_to
                if int(up_to[-1]["ts"]) == bar_ts:
                    bar_by_coin[key] = up_to[-1]
        # 大盤濾網：只用「已經收盤」的日線——日 K 開盤時間 + 1 天 ≤ 這根收盤時間
        # 才算收盤。只看「開盤時間 < 這根收盤」會把當天還沒收盤的日 K 也算進來，
        # 補跑多根時等於偷看了未來（那根日 K 在訊號 K 收盤時根本還沒走完）。
        daily_up_to = [c for c in btc_daily_candles
                       if int(c["ts"]) + DAY_MS <= bar_close_ts]
        filter_on = btc_filter_ok(daily_up_to)
        state["filter_on"] = filter_on
        eth_daily_up_to = [c for c in (eth_daily_candles or [])
                           if int(c["ts"]) + DAY_MS <= bar_close_ts]
        # 成交額排名：傳進來的排名 K 線可能含這根之後的未來 K 線（補跑多根時），
        # 先截到「收盤時間 ≤ 這根收盤」的 K 線再排名（12H K 收盤時間 = ts + 12H）。
        # 沒另外傳排名 K 線時，下面用 hist 拼，hist 本來就只到這根為止，不用再截。
        rank_hist = turnover_hist
        if rank_hist is not None:
            rank_hist = {coin: [c for c in cs if int(c["ts"]) + BAR_MS <= bar_close_ts]
                         for coin, cs in rank_hist.items()}
        if rank_hist is None:
            # 沒另外傳排名用的 K 線時，自己從各持倉鍵的歷史拼一份「每幣一組」：
            # 優先用幣名本身的 K 線（G1L），其次用 00 切法（多切法），再其次用第一組
            rank_hist = {}
            for key, cs in hist.items():
                rank_hist.setdefault(_coin_of(key), cs)
            for key, cs in hist.items():
                if key.endswith("@00"):
                    rank_hist[_coin_of(key)] = cs
            for key, cs in hist.items():
                if "@" not in key:
                    rank_hist[key] = cs
        top30, _turn = turnover_rank(rank_hist, turnover_days, top_n)
        state["top30"] = top30

        # 1) 待成交單在這根開盤成交：先出場，再按成交額順序進場
        pending = state.get("pending") or {}
        carried = {}  # 這根沒 K 線、成交不了的單，留到下一根再試，不作廢
        if pending:
            state["pending"] = {}
            for key, order in sorted(pending.items(),
                                     key=lambda kv: 0 if kv[1]["action"] == "exit" else 1):
                bar = bar_by_coin.get(key)
                if bar is None:
                    carried[key] = order
                    continue
                if order["action"] == "exit" and key in state["positions"]:
                    _close_pos(state, key, float(bar["open"]), bar_ts,
                               strat.trade_exit_reason(order))
                elif order["action"] == "entry" and key not in state["positions"]:
                    # 槓桿上限：開這筆之後總名目 / 總權益（已實現 + 以開盤價計的浮動損益，
                    # 跟網站顯示同一套）> 1.5 倍，整筆略過、不縮小。
                    # 倉位大小：風險基準由策略參數決定（G1L 用已實現權益；V2X 用含浮動盈虧的
                    # 總權益），再除以 risk_divisor（V2X 是 3，G1L 是 1）。
                    if risk_base_name == "total_equity":
                        risk_base = _total_equity_at_open(state, bar_by_coin, hist)
                    else:
                        risk_base = state["equity"]
                    qty = position_qty(risk_base, order["stop_distance"],
                                       risk_pct / risk_divisor)
                    new_notional = qty * float(bar["open"])
                    existing = _total_notional_at_open(state, bar_by_coin, hist)
                    total_equity = _total_equity_at_open(state, bar_by_coin, hist)
                    if total_equity <= 0 or (existing + new_notional) / total_equity > max_lev:
                        continue
                    _open_pos(state, key, _coin_of(key), _slice_of(key),
                              float(bar["open"]), bar_ts,
                              order["stop_distance"], order.get("reason") or "", qty)

        # 2) 盤中止損 / 保本 / 半倉停利（止損優先於其他出場；+1R 觸發當根只移止損，
        # 下一根才檢查保本止損；同一根同時碰到停損和 5R，先算停損）
        stopped = set()
        for key in list(state["positions"].keys()):
            pos = state["positions"][key]
            bar = bar_by_coin.get(key)
            if bar is None:
                continue
            entry, stop, r = pos["entry_price"], pos["stop_price"], pos["r"]
            lo, hi, op = float(bar["low"]), float(bar["high"]), float(bar["open"])
            if lo <= stop:
                reason = "保本止損" if pos["breakeven_active"] else "止損"
                # 跳空越過止損：開盤就已經在止損價之外，用開盤價成交
                # （多單取開盤價和止損價較低的），不是用止損價
                _close_pos(state, key, min(op, stop), bar_ts, reason)
                stopped.add(key)
                continue
            if (partial_tp_r is not None and not pos.get("partial_tp_done")
                    and hi >= entry + partial_tp_r * r):
                _partial_close(state, key, entry + partial_tp_r * r, bar_ts)
            if hi >= entry + r and not pos["breakeven_active"]:
                new_stop = breakeven_stop(entry, "long")
                pos["stop_price"] = max(pos["stop_price"], new_stop)  # 只收緊不放鬆
                pos["breakeven_active"] = True
        # 3) 資金費：持倉到這根收盤、且區間內有結算時間，照實際費率扣/加
        for key in list(state["positions"].keys()):
            pos = state["positions"][key]
            bar = bar_by_coin.get(key)
            if bar is None:
                continue
            fmap = funding_maps.get(pos.get("coin", _coin_of(key))) or {}
            for st in settlement_times_between(bar_ts, bar_close_ts):
                rate = fmap.get(st)
                if rate is None:
                    continue
                amt = funding_pnl("long", rate, pos["qty"], float(bar["close"]))
                pos["funding_total"] = pos.get("funding_total", 0.0) + amt
                state["equity"] += amt

        # 4) 收盤訊號（只用已收盤 K 線，不含未來）
        new_pending = {}
        entry_candidates = []  # (成交額排名順序, 持倉鍵, stop_distance, reason)
        for key, cs in hist.items():
            bar = bar_by_coin.get(key)
            if bar is None:
                continue
            coin = _coin_of(key)
            # 這根已經止損出場的持倉鍵，收盤訊號階段完全跳過：不掛進場單、也不掛出場單，
            # 下一根起才可以再依規則判斷。（注意：_close_pos 已經把倉位從 positions 拿掉，
            # 所以這個判斷一定要寫在「if key in positions」外面，寫在裡面永遠走不到。）
            if key in stopped:
                continue
            mid, upper = keltner_bands(cs, ema_p, atr_p, ch_mult)
            atr_stop = stop_atr(cs, atr_s)
            if mid is None or upper is None or atr_stop is None:
                continue  # 暖機不足，跳過
            c = float(bar["close"])
            if key in state["positions"]:
                pos = state["positions"][key]
                # 時間停損看「收盤價」：只要有一根收盤 ≥ 進場價 + 1R，就不再受時間停損限制
                if time_stop_bars is not None and c >= pos["entry_price"] + pos["r"]:
                    pos["saw_1r_close"] = True
                if c < mid:
                    new_pending[key] = {"action": "exit", "stop_distance": None,
                                        "reason": strat.mid_break_reason()}
                elif (time_stop_bars is not None and not pos.get("saw_1r_close")
                        and pos.get("bars_held", 0) + 1 >= time_stop_bars):
                    # 進場起連同進場那根共 10 根收盤內，沒有任何收盤 ≥ 進場價 + 1R：
                    # 在第 10 根收盤後掛出場單，下一根開盤平倉
                    new_pending[key] = {"action": "exit", "stop_distance": None,
                                        "reason": "時間停損"}
            else:
                ok, dist, reason = strat.entry_signal(cs, mid, upper, atr_stop, params)
                if ok and dist is not None:
                    fctx = {"filter_on": filter_on,
                            "funding_map": funding_maps.get(coin) or {},
                            "bar_close_ts": bar_close_ts,
                            "btc_daily": daily_up_to,
                            "eth_daily": eth_daily_up_to}
                    if coin in top30 and strat.entry_filters_ok(coin, fctx):
                        entry_candidates.append((top30.index(coin), key, dist, reason))
        # 進場候選按成交額由大到小（top30 順序）記錄，下一根開盤依序成交
        for _rank, key, dist, reason in sorted(entry_candidates, key=lambda t: t[0]):
            new_pending[key] = {"action": "entry", "stop_distance": dist, "reason": reason}
        # 沒成交而保留的舊單優先，新訊號不覆蓋它（同一持倉鍵不會同時有兩筆待成交單）
        for k, v in new_pending.items():
            carried.setdefault(k, v)
        state["pending"] = carried

        # 5) 資金曲線（持倉已過幾根 12H：只有自己的切法有新 K 線那根才算一根）
        if time_stop_bars is not None:
            for key, pos in state["positions"].items():
                if key in bar_by_coin:
                    pos["bars_held"] = pos.get("bars_held", 0) + 1
        _append_curve(state, bar_ts, hist)
        state["last_processed_ts"] = bar_ts

    # 收尾（只有傳了 ETH 日線的策略才有）：山寨季濾網與各幣資金費率狀態，給網站顯示
    if eth_daily_candles is not None and new_ts_list:
        last_close_ts = new_ts_list[-1] + BAR_MS
        # 山寨季濾網顯示用：同樣只用已經收盤的日線（開盤 + 1 天 ≤ 最後一根收盤）
        btc_up = [c for c in btc_daily_candles if int(c["ts"]) + DAY_MS <= last_close_ts]
        eth_up = [c for c in eth_daily_candles if int(c["ts"]) + DAY_MS <= last_close_ts]
        alt_fn = getattr(strat, "altseason_ok", None)
        if alt_fn is not None:
            state["altseason_on"] = bool(alt_fn(eth_up, btc_up))
        limit = getattr(strat, "FUNDING_LIMIT", None)
        if limit is not None:
            funding_status = {}
            for coin in state.get("universe", []):
                rate = last_funding_rate(funding_maps.get(coin) or {}, last_close_ts)
                funding_status[coin] = {"rate": rate,
                                        "ok": True if rate is None else rate <= limit}
            state["funding_status"] = funding_status
    return state


def positions_view(state, mark_prices):
    """網站顯示用的持倉 list：每筆含幣、進場價、止損、浮盈虧、R 倍數。
    mark_prices 以幣名為鍵。多切法時多帶 slice；有時間停損時多帶 bars_held /
    saw_1r_close；有半倉停利時多帶 partial_tp_done。G1L 沒有這些欄位，格式和改版前一樣。"""
    out = []
    for key, pos in state.get("positions", {}).items():
        coin = pos.get("coin", _coin_of(key))
        mp = mark_prices.get(coin)
        if mp is None:
            mp = pos["entry_price"]
        unreal = (mp - pos["entry_price"]) * pos["qty"]
        notional = pos["qty"] * mp
        r = pos.get("r") or 0.0
        row = {
            "coin": coin, "symbol": f"{coin}-USDT-SWAP", "direction": "long",
            "entry_price": pos["entry_price"], "entry_ts": pos["entry_ts"],
            "qty": round(pos["qty"], 6), "notional": round(notional, 2),
            "mark_price": mp, "unrealized_pnl": round(unreal, 2),
            "unrealized_pct": round(unreal / notional * 100, 2) if notional > 0 else 0.0,
            "stop_price": pos["stop_price"], "initial_stop": pos["initial_stop"],
            "take_profit": "訊號出場",
            "r_current": round((mp - pos["entry_price"]) / r, 2) if r > 0 else 0.0,
            "breakeven_active": pos["breakeven_active"],
            "funding_total": round(pos.get("funding_total", 0.0), 4),
        }
        if pos.get("slice"):
            row["slice"] = pos["slice"]
        if "bars_held" in pos:
            row["bars_held"] = pos["bars_held"]
        if "saw_1r_close" in pos:
            row["saw_1r_close"] = pos["saw_1r_close"]
        if "partial_tp_done" in pos:
            row["partial_tp_done"] = pos["partial_tp_done"]
        out.append(row)
    out.sort(key=lambda p: (p["coin"], p.get("slice", "")))
    return out

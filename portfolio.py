# -*- coding: utf-8 -*-
"""多倉位組合引擎（G1L 帳戶專用）：一個帳戶同時持有多個幣，共用同一份資金。
沿用 engine.py 的共用規則：只在 K 線收盤後判斷訊號、下一根開盤成交、不偷看未來；
同一根 K 線內止損優先；手續費每邊 0.05%、滑價每邊 0.01%；資金費照 OKX 公開實際費率；
+1R 後止損移到保本 +0.14%（只收緊，同一根只移止損、下一根才檢查保本止損）；
跳空越過止損用開盤價成交。狀態全存 JSON，逐根處理，重複執行不重複開單。
與 engine.py 單倉位引擎不同：positions 是 {幣: 持倉}，pending 是 {幣: 待成交單}。
"""
from engine import (INITIAL_EQUITY, effective_price, calc_fee, breakeven_stop,
                    funding_pnl, settlement_times_between)
from strategies.g1l_keltner import (keltner_bands, stop_atr, btc_filter_ok,
                                    turnover_rank, position_qty, DEFAULT_PARAMS)

BAR_MS = 12 * 3600000  # 12H


def new_portfolio_account(cfg):
    params = dict(DEFAULT_PARAMS)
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


def _close_pos(state, coin, exit_price_raw, exit_ts, exit_reason):
    """平掉某幣的多單：算有效價、手續費、損益，寫一筆交易紀錄（含 coin），回傳淨損益。
    進場手續費已在開倉時從 equity 扣掉；資金費已在持倉期間逐根加進 equity，
    這裡只加 gross - exit_fee（不再重複加）。"""
    pos = state["positions"].pop(coin)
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
    state["trades"].append(trade)
    return trade


def _open_pos(state, coin, open_raw, bar_ts, stop_distance, reason):
    """在開盤價做多：數量讓「進場價到初始停損的距離」= 已實現權益 × risk_pct。
    回傳新持倉，數量 <=0 回傳 None。"""
    equity = state["equity"]
    risk_pct = float(state["params"].get("risk_pct", 0.005))
    qty = position_qty(equity, stop_distance, risk_pct)
    if qty <= 0:
        return None
    entry_price = effective_price(open_raw, buy=True)
    entry_fee = calc_fee(qty * entry_price)
    state["equity"] -= entry_fee
    state["positions"][coin] = {
        "coin": coin, "direction": "long", "entry_price": entry_price,
        "entry_ts": bar_ts, "qty": qty, "notional": round(qty * entry_price, 2),
        "initial_stop": open_raw - stop_distance, "stop_price": open_raw - stop_distance,
        "r": stop_distance, "breakeven_active": False,
        "funding_total": 0.0, "entry_fee": entry_fee, "entry_reason": reason,
    }
    return state["positions"][coin]


def _total_notional_at_open(state, bar_by_coin):
    """現有持倉在「這根 K 線開盤價」的總名目價值（槓桿上限檢查用）。
    某幣這根沒 K 線時，用進場價估算。"""
    total = 0.0
    for coin, pos in state["positions"].items():
        bar = bar_by_coin.get(coin)
        price = float(bar["open"]) if bar else pos["entry_price"]
        total += pos["qty"] * price
    return total


def _total_equity_at_open(state, bar_by_coin):
    """總權益（跟網站顯示同一套）：已實現權益 + 以這根開盤價計算的浮動損益。
    進場檢查 1.5 倍槓桿上限時，分母用這個；倉位大小仍只用已實現權益的 0.5%，不要混用。
    某幣這根沒 K 線時，它的浮動損益當 0（用進場價估）。"""
    total = state["equity"]
    for coin, pos in state["positions"].items():
        bar = bar_by_coin.get(coin)
        price = float(bar["open"]) if bar else pos["entry_price"]
        total += pos["qty"] * (price - pos["entry_price"])
    return total


def calc_total_leverage(state, mark_prices):
    """當前總槓桿 = 所有持倉總名目價值（以標記價計）÷ 總權益（現金 + 未實現損益）。
    沒有持倉回傳 0。"""
    if not state["positions"]:
        return 0.0
    equity = state["equity"]
    total = 0.0
    for coin, pos in state["positions"].items():
        mp = mark_prices.get(coin)
        if mp is None:
            mp = pos["entry_price"]
        total += pos["qty"] * mp
        equity += (mp - pos["entry_price"]) * pos["qty"]
    if equity <= 0:
        return 0.0
    return round(total / equity, 4)


def calc_portfolio_stats(state, mark_prices):
    """績效統計（跟 engine.calc_stats 同一套算法，只是持倉是多個幣）。"""
    trades = state.get("trades", [])
    curve = state.get("equity_curve", [])
    initial = state.get("initial_equity", INITIAL_EQUITY)
    equity = state["equity"]
    unreal = 0.0
    for coin, pos in state.get("positions", {}).items():
        mp = mark_prices.get(coin)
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


def _append_curve(state, bar_ts, close_prices):
    """這根 12H 收盤時的資金（現金 + 未實現損益，以收盤價計），並逐根更新
    歷史最高資金與最大回撤（存在 state，不受資金曲線抽樣影響）。"""
    equity = state["equity"]
    for coin, pos in state["positions"].items():
        c = close_prices.get(coin)
        if c is not None:
            equity += (c - pos["entry_price"]) * pos["qty"]
    equity = round(equity, 2)
    state["equity_curve"].append({"ts": int(bar_ts), "equity": equity})
    peak = max(state.get("peak_equity", state.get("initial_equity", INITIAL_EQUITY)), equity)
    state["peak_equity"] = peak
    if peak > 0:
        dd = (peak - equity) / peak * 100
        state["max_drawdown_pct"] = round(max(state.get("max_drawdown_pct", 0.0), dd), 2)


def process_new_bars(state, candles_by_coin, btc_daily_candles, funding_maps=None):
    """逐根處理新的 12H K 線（所有幣共用同一組 12H 時間戳，UTC 00:00 / 12:00 收盤）。
    candles_by_coin：{幣: 依 ts 遞增的已收盤 K 線}；btc_daily_candles：BTC 已收盤日線；
    funding_maps：{幣: {fundingTime_ms: rate}}，沒有就當 0。
    只處理 ts > last_processed_ts 的新 K 線；第一次執行時只處理最新一根
    （之前的是暖機歷史，不灌交易紀錄）。重複執行同一批 K 線不會重複開單。
    每根的順序：1) 上一根收盤訊號的待成交單在這根開盤成交（先出場、再按成交額順序進場，
    進場前檢查 1.5 倍槓桿上限，分母是已實現權益 + 以開盤價計的浮動損益；這根沒該幣 K 線的單
    留到下一根再試，不作廢）；2) 盤中止損 / 保本（止損優先）；3) 資金費；4) 收盤訊號
    （跌破中軌 → 待出場；突破上軌 + 濾網開 + 前 30 名 → 待進場，按成交額排序記錄；
    這根剛止損出場的幣，收盤訊號階段完全跳過，下一根起才可以再依規則判斷）。"""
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

    # 所有幣的新 K 線時間戳（遞增）；第一次只取最新一根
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
        # 這根各幣的 K 線（到這根為止的歷史，含這根）
        hist = {}
        bar_by_coin = {}
        for coin, cs in candles_by_coin.items():
            up_to = [c for c in cs if int(c["ts"]) <= bar_ts]
            if up_to:
                hist[coin] = up_to
                if int(up_to[-1]["ts"]) == bar_ts:
                    bar_by_coin[coin] = up_to[-1]
        # 大盤濾網：用收盤時間 <= 這根收盤的日線（已收盤的才在資料裡）
        daily_up_to = [c for c in btc_daily_candles if int(c["ts"]) < bar_close_ts]
        filter_on = btc_filter_ok(daily_up_to)
        state["filter_on"] = filter_on
        # 成交額排名（用這根以前的歷史算）
        top30, _turn = turnover_rank(hist, turnover_days, top_n)
        state["top30"] = top30

        # 1) 待成交單在這根開盤成交：先出場，再按成交額順序進場
        pending = state.get("pending") or {}
        carried = {}  # 這根沒 K 線、成交不了的單，留到下一根再試，不作廢
        if pending:
            state["pending"] = {}
            for coin, order in sorted(pending.items(),
                                      key=lambda kv: 0 if kv[1]["action"] == "exit" else 1):
                bar = bar_by_coin.get(coin)
                if bar is None:
                    carried[coin] = order
                    continue
                if order["action"] == "exit" and coin in state["positions"]:
                    _close_pos(state, coin, float(bar["open"]), bar_ts, "訊號出場")
                elif order["action"] == "entry" and coin not in state["positions"]:
                    # 槓桿上限：開這筆之後總名目 / 總權益（已實現 + 以開盤價計的浮動損益，
                    # 跟網站顯示同一套）> 1.5 倍，整筆略過、不縮小。
                    # 倉位大小仍只用已實現權益的 0.5% 算，不受浮動損益影響。
                    qty = position_qty(state["equity"], order["stop_distance"],
                                       float(params.get("risk_pct", 0.005)))
                    new_notional = qty * float(bar["open"])
                    existing = _total_notional_at_open(state, bar_by_coin)
                    total_equity = _total_equity_at_open(state, bar_by_coin)
                    if total_equity <= 0 or (existing + new_notional) / total_equity > max_lev:
                        continue
                    _open_pos(state, coin, float(bar["open"]), bar_ts,
                              order["stop_distance"], order.get("reason") or "")

        # 2) 盤中止損 / 保本（止損優先於其他出場；+1R 觸發當根只移止損，下一根才檢查保本止損）
        stopped = set()
        for coin in list(state["positions"].keys()):
            pos = state["positions"][coin]
            bar = bar_by_coin.get(coin)
            if bar is None:
                continue
            entry, stop, r = pos["entry_price"], pos["stop_price"], pos["r"]
            lo, hi, op = float(bar["low"]), float(bar["high"]), float(bar["open"])
            if lo <= stop:
                reason = "保本止損" if pos["breakeven_active"] else "止損"
                # 跳空越過止損：開盤就已經在止損價之外，用開盤價成交
                # （多單取開盤價和止損價較低的），不是用止損價
                _close_pos(state, coin, min(op, stop), bar_ts, reason)
                stopped.add(coin)
            elif hi >= entry + r and not pos["breakeven_active"]:
                new_stop = breakeven_stop(entry, "long")
                pos["stop_price"] = max(pos["stop_price"], new_stop)  # 只收緊不放鬆
                pos["breakeven_active"] = True
        # 3) 資金費：持倉到這根收盤、且區間內有結算時間，照實際費率扣/加
        for coin in list(state["positions"].keys()):
            pos = state["positions"][coin]
            bar = bar_by_coin.get(coin)
            if bar is None:
                continue
            fmap = funding_maps.get(coin) or {}
            for st in settlement_times_between(bar_ts, bar_close_ts):
                rate = fmap.get(st)
                if rate is None:
                    continue
                amt = funding_pnl("long", rate, pos["qty"], float(bar["close"]))
                pos["funding_total"] = pos.get("funding_total", 0.0) + amt
                state["equity"] += amt

        # 4) 收盤訊號（只用已收盤 K 線，不含未來）
        close_prices = {}
        new_pending = {}
        entry_candidates = []  # (成交額排名順序, 幣, stop_distance, reason)
        for coin, cs in hist.items():
            bar = bar_by_coin.get(coin)
            if bar is None:
                continue
            # 這根已經止損出場的幣，收盤訊號階段完全跳過：不掛進場單、也不掛出場單，
            # 下一根起才可以再依規則判斷。（注意：_close_pos 已經把倉位從 positions 拿掉，
            # 所以這個判斷一定要寫在「if coin in positions」外面，寫在裡面永遠走不到。）
            if coin in stopped:
                continue
            close_prices[coin] = float(bar["close"])
            mid, upper = keltner_bands(cs, ema_p, atr_p, ch_mult)
            atr_stop = stop_atr(cs, atr_s)
            if mid is None or upper is None or atr_stop is None:
                continue  # 暖機不足，跳過
            c = float(bar["close"])
            if coin in state["positions"]:
                if c < mid:
                    new_pending[coin] = {"action": "exit", "stop_distance": None,
                                         "reason": "收盤跌破中軌"}
            else:
                if c > upper and filter_on and coin in top30:
                    entry_candidates.append((top30.index(coin), coin,
                                             st_mult * atr_stop, "收盤突破上軌"))
        # 進場候選按成交額由大到小（top30 順序）記錄，下一根開盤依序成交
        for _rank, coin, dist, reason in sorted(entry_candidates, key=lambda t: t[0]):
            new_pending[coin] = {"action": "entry", "stop_distance": dist, "reason": reason}
        # 沒成交而保留的舊單優先，新訊號不覆蓋它（同一幣不會同時有兩筆待成交單）
        for k, v in new_pending.items():
            carried.setdefault(k, v)
        state["pending"] = carried

        # 5) 資金曲線
        _append_curve(state, bar_ts, close_prices)
        state["last_processed_ts"] = bar_ts
    return state


def positions_view(state, mark_prices):
    """網站顯示用的持倉 list：每筆含幣、進場價、止損、浮盈虧、R 倍數。"""
    out = []
    for coin, pos in state.get("positions", {}).items():
        mp = mark_prices.get(coin)
        if mp is None:
            mp = pos["entry_price"]
        unreal = (mp - pos["entry_price"]) * pos["qty"]
        notional = pos["qty"] * mp
        r = pos.get("r") or 0.0
        out.append({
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
        })
    out.sort(key=lambda p: p["coin"])
    return out

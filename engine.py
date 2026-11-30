# -*- coding: utf-8 -*-
"""紙上交易引擎（所有策略共用）。
核心規則：
- 只在 K 線收盤後判斷訊號，下一根 K 線開盤價成交，絕不偷看未來。
- 同一根 K 線內止損和其他出場同時可能發生，先算止損。
- 成本：手續費每邊 0.05%，滑價每邊 0.01%（對成交價不利方向），再加資金費。
- 倉位：每筆風險 = 當下資金 1%，數量 = 風險 ÷ |進場價-初始止損|，名目最多 5 倍資金。
- 保本：價格達到 +1R 後，止損移到「保本 +0.14%」，只收緊不放鬆。
- 反手：先平舊倉再開新倉，兩筆都扣成本，都在同一下一根開盤價成交。
- 狀態全存 JSON，逐根處理，重複執行不重複開單，漏跑可補上。
"""
import math
from datetime import datetime, timezone, timedelta

FEE_RATE = 0.0005          # 每邊 0.05%
SLIPPAGE_RATE = 0.0001     # 每邊 0.01%（1bp）
RISK_PCT = 0.01            # 每筆風險 1%
MAX_LEVERAGE = 5.0         # 名目價值最多 5 倍資金
BREAKEVEN_EXTRA = 0.0014   # 保本 +0.14%
INITIAL_EQUITY = 10000.0
SETTLEMENT_HOURS_UTC = (0, 8, 16)


# ---------- 成本與倉位（可單獨測試的純函數） ----------

def effective_price(price, buy):
    """滑價：買入付更高價、賣出收更低價（對交易者不利的方向）。"""
    return price * (1 + SLIPPAGE_RATE) if buy else price * (1 - SLIPPAGE_RATE)


def calc_fee(notional):
    return notional * FEE_RATE


def calc_position_size(equity, entry_price, stop_distance):
    """回傳 (數量, 名目價值)。風險 = 資金×1%，數量 = 風險 ÷ 止損距離，
    再用「名目最多 5 倍資金」封頂。止損距離 <=0 回傳 0。"""
    if equity <= 0 or entry_price <= 0 or stop_distance <= 0:
        return 0.0, 0.0
    risk = equity * RISK_PCT
    qty = risk / stop_distance
    max_qty = (MAX_LEVERAGE * equity) / entry_price
    qty = min(qty, max_qty)
    return qty, qty * entry_price


def breakeven_stop(entry_price, direction):
    """保本止損價：多單 entry×(1+0.14%)，空單 entry×(1-0.14%)。"""
    if direction == "long":
        return entry_price * (1 + BREAKEVEN_EXTRA)
    return entry_price * (1 - BREAKEVEN_EXTRA)


# ---------- 資金費 ----------

def settlement_times_between(start_ms_exclusive, end_ms_inclusive):
    """回傳 (start, end] 區間內的 UTC 00/08/16 結算時間戳（毫秒）。"""
    out = []
    start = datetime.fromtimestamp(start_ms_exclusive / 1000, tz=timezone.utc)
    end = datetime.fromtimestamp(end_ms_inclusive / 1000, tz=timezone.utc)
    day = start.date() - timedelta(days=1)
    while day <= end.date() + timedelta(days=1):
        for h in SETTLEMENT_HOURS_UTC:
            t = datetime(day.year, day.month, day.day, h, tzinfo=timezone.utc)
            ms = int(t.timestamp() * 1000)
            if start_ms_exclusive < ms <= end_ms_inclusive:
                out.append(ms)
        day += timedelta(days=1)
    return sorted(out)


def funding_pnl(direction, rate, qty, price):
    """資金費損益（已含正負）：費率為正時多單付錢、空單收錢。
    direction long=+1, short=-1；回傳加到資金的金額（付錢為負）。"""
    sign = 1 if direction == "long" else -1
    return -sign * rate * qty * price


# ---------- 帳戶狀態 ----------

def new_account(cfg):
    return {
        "id": cfg["id"], "strategy": cfg["strategy"], "symbol": cfg["symbol"],
        "timeframe": cfg["timeframe"], "params": cfg.get("params", {}),
        "equity": INITIAL_EQUITY, "initial_equity": INITIAL_EQUITY,
        "position": None, "trades": [], "equity_curve": [],
        # 歷史最高資金 / 最大回撤（%）存在 state 裡逐根更新，資金曲線縮減也不會少算
        "peak_equity": INITIAL_EQUITY, "max_drawdown_pct": 0.0,
        "last_processed_ts": None, "pending": None, "ctx": {},
    }


def downsample_equity_curve(curve, keep_recent=500, stride=6):
    """資金曲線抽樣保留：最近 keep_recent 點全部留著，較舊的每 stride 點留 1 點，
    並且一定保留舊資料裡資金最高的那一點（否則回撤會被抽樣抽掉）。
    回傳仍依 ts 遞增。長度不足上限時原樣回傳。"""
    if len(curve) <= 2000:
        return list(curve)
    recent = list(curve[-keep_recent:])
    older = list(curve[:-keep_recent])
    sampled = list(older[::stride])
    if older:
        peak_pt = max(older, key=lambda p: p["equity"])
        if peak_pt not in sampled:
            sampled.append(peak_pt)
        if older[-1] not in sampled:
            sampled.append(older[-1])
    sampled.sort(key=lambda p: p["ts"])
    return sampled + recent


def backfill_peak_drawdown(state):
    """舊版 state 沒有 peak_equity / max_drawdown_pct 時，從現有資金曲線補算一次，
    之後逐根更新。"""
    curve = state.get("equity_curve") or []
    if "peak_equity" not in state or "max_drawdown_pct" not in state:
        peak, mdd = state.get("initial_equity", INITIAL_EQUITY), 0.0
        for pt in curve:
            e = pt["equity"]
            peak = max(peak, e)
            if peak > 0:
                mdd = max(mdd, (peak - e) / peak * 100)
        state["peak_equity"] = peak
        state["max_drawdown_pct"] = round(mdd, 2)
    return state


def _close_position(state, exit_price_raw, exit_ts, exit_reason, buy_to_close):
    """平倉：算有效價、手續費、損益，寫一筆交易紀錄，回傳淨損益。"""
    pos = state["position"]
    # 平多單是賣出（buy=False），平空單是買入（buy=True）
    exit_price = effective_price(exit_price_raw, buy_to_close)
    qty = pos["qty"]
    direction_sign = 1 if pos["direction"] == "long" else -1
    gross = direction_sign * (exit_price - pos["entry_price"]) * qty
    exit_fee = calc_fee(qty * exit_price)
    funding = pos.get("funding_total", 0.0)
    # 進場手續費已在開倉時從 equity 扣掉，淨損益要把它也算進去；
    # equity 這裡只加 gross - exit_fee + funding（進場費不再重複扣）
    net = gross - pos.get("entry_fee", 0.0) - exit_fee + funding
    # 進場手續費已在開倉時扣掉；資金費已在持倉期間逐根加進 equity，
    # 這裡只加 gross - exit_fee（不再重複加資金費）
    state["equity"] += gross - exit_fee
    r = pos.get("r", 0.0) or 0.0
    risk_amt = qty * r
    trade = {
        "entry_ts": pos["entry_ts"], "exit_ts": exit_ts,
        "direction": pos["direction"],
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
    state["position"] = None
    return trade


def _open_position(state, direction, open_price_raw, bar_ts, stop_distance, reason):
    """在開盤價開倉：算數量（1% 風險、5 倍封頂）、有效價、進場手續費。"""
    equity = state["equity"]
    buy = direction == "long"
    entry_price = effective_price(open_price_raw, buy)
    qty, notional = calc_position_size(equity, open_price_raw, stop_distance)
    if qty <= 0:
        return None
    entry_fee = calc_fee(qty * entry_price)
    state["equity"] -= entry_fee
    if direction == "long":
        stop_price = open_price_raw - stop_distance
    else:
        stop_price = open_price_raw + stop_distance
    state["position"] = {
        "direction": direction, "entry_price": entry_price,
        "entry_ts": bar_ts, "qty": qty, "notional": notional,
        "initial_stop": stop_price, "stop_price": stop_price,
        "r": stop_distance, "breakeven_active": False,
        "funding_total": 0.0, "entry_fee": entry_fee, "entry_reason": reason,
        "stop_mode": "intrabar",
    }
    return state["position"]


def _bar_duration_ms(timeframe):
    return {"1H": 3600000, "4H": 14400000, "1Dutc": 86400000}.get(timeframe, 3600000)


# ---------- 主處理迴圈 ----------

def process_candles(state, candles, strategy_mod, funding_map=None):
    """逐根處理已收盤 K 線。candles 依 ts 遞增、只含已收盤。
    只處理 ts > last_processed_ts 的新 K 線；第一次執行時只處理最新一根
    （之前的是暖機歷史，不灌交易紀錄）。重複執行同一批 K 線不會重複開單。
    funding_map：{fundingTime_ms: rate}，沒有就當 0。"""
    funding_map = funding_map or {}
    if not candles:
        return state
    if state["last_processed_ts"] is None:
        start_idx = len(candles) - 1  # 第一次：只從最新一根開始往前跑
    else:
        start_idx = next((i for i, c in enumerate(candles) if c["ts"] > state["last_processed_ts"]),
                         len(candles))
    params = state["params"]
    duration = _bar_duration_ms(state["timeframe"])
    for idx in range(start_idx, len(candles)):
        bar = candles[idx]
        bar_ts = int(bar["ts"])
        bar_close = bar_ts + duration
        stopped_this_bar = False

        # 1) 上一根收盤訊號的待成交單，在這根開盤價成交
        pending = state.get("pending")
        if pending is not None:
            state["pending"] = None
            action = pending["action"]
            if action in ("exit", "flip_long", "flip_short") and state["position"] is not None:
                pos = state["position"]
                buy_to_close = pos["direction"] == "short"
                reason = pending.get("exit_reason") or pending.get("reason") or "訊號出場"
                # 反手的平倉原因寫「反手」，單純出場寫原原因
                if action.startswith("flip"):
                    reason = "反手"
                _close_position(state, float(bar["open"]), bar_ts, reason, buy_to_close)
            if action in ("long", "short", "flip_long", "flip_short"):
                direction = "long" if action in ("long", "flip_long") else "short"
                pos = _open_position(state, direction, float(bar["open"]), bar_ts,
                                     pending.get("stop_distance") or 0.0, pending.get("reason") or "")
                if pos is not None:
                    pos["stop_mode"] = pending.get("stop_mode", "intrabar")

        # 2) 盤中 / 收盤止損與保本（止損優先於其他出場）
        pos = state["position"]
        if pos is not None:
            mode = pos.get("stop_mode", "intrabar")
            if mode == "intrabar":
                entry, stop = pos["entry_price"], pos["stop_price"]
                r = pos["r"]
                # (a) 先算原本的止損有沒有被碰到
                hit = False
                if pos["direction"] == "long" and float(bar["low"]) <= stop:
                    hit = True
                if pos["direction"] == "short" and float(bar["high"]) >= stop:
                    hit = True
                if hit:
                    reason = "保本止損" if pos["breakeven_active"] else "止損"
                    # 跳空越過止損：開盤就已經在止損價之外，用開盤價成交
                    # （多單取開盤價和止損價較低的，空單取較高的），不是用止損價
                    if pos["direction"] == "long":
                        exit_raw = min(float(bar["open"]), stop)
                    else:
                        exit_raw = max(float(bar["open"]), stop)
                    _close_position(state, exit_raw, bar_ts, reason,
                                    buy_to_close=(pos["direction"] == "short"))
                    stopped_this_bar = True
                else:
                    # (b) 沒被止損，再看有沒有賺到 +1R → 移到保本+0.14%
                    # 保守做法：這一根只移止損，不檢查保本止損。
                    # 同一根同時碰到 +1R 和保本價時不知道哪個先發生，下一根才開始檢查保本止損。
                    triggered = False
                    if pos["direction"] == "long" and float(bar["high"]) >= entry + r:
                        triggered = True
                    if pos["direction"] == "short" and float(bar["low"]) <= entry - r:
                        triggered = True
                    if triggered and not pos["breakeven_active"]:
                        new_stop = breakeven_stop(entry, pos["direction"])
                        # 只收緊不放鬆
                        if pos["direction"] == "long":
                            pos["stop_price"] = max(pos["stop_price"], new_stop)
                        else:
                            pos["stop_price"] = min(pos["stop_price"], new_stop)
                        pos["breakeven_active"] = True
            # 資金費：持倉到這根收盤、且區間內有結算時間，就照實際費率扣/加
            if state["position"] is not None:
                for st in settlement_times_between(bar_ts, bar_close):
                    rate = funding_map.get(st)
                    if rate is None:
                        continue
                    p = state["position"]
                    amt = funding_pnl(p["direction"], rate, p["qty"], float(bar["close"]))
                    p["funding_total"] = p.get("funding_total", 0.0) + amt
                    state["equity"] += amt

        # 3) 收盤訊號（只用已收盤 K 線：candles[:idx+1]，不含未來）
        if not stopped_this_bar:
            pos_now = state["position"]
            # 策略 3（close 模式）：先用收盤價判斷止損 / 保本，止損優先
            if pos_now is not None and pos_now.get("stop_mode") == "close":
                entry, stop, r = pos_now["entry_price"], pos_now["stop_price"], pos_now["r"]
                c = float(bar["close"])
                # 保守做法：這一根剛移到保本時，不檢查保本止損，下一根才開始檢查
                just_activated = False
                if pos_now["direction"] == "long" and c >= entry + r and not pos_now["breakeven_active"]:
                    new_stop = breakeven_stop(entry, "long")
                    pos_now["stop_price"] = max(stop, new_stop)
                    pos_now["breakeven_active"] = True
                    stop = pos_now["stop_price"]
                    just_activated = True
                if pos_now["direction"] == "short" and c <= entry - r and not pos_now["breakeven_active"]:
                    new_stop = breakeven_stop(entry, "short")
                    pos_now["stop_price"] = min(stop, new_stop)
                    pos_now["breakeven_active"] = True
                    stop = pos_now["stop_price"]
                    just_activated = True
                hit_close = (not just_activated) and (
                    (pos_now["direction"] == "long" and c <= stop) or
                    (pos_now["direction"] == "short" and c >= stop))
                if hit_close:
                    reason = "保本止損" if pos_now["breakeven_active"] else "止損"
                    state["pending"] = {"action": "exit", "stop_distance": None,
                                        "stop_mode": "close", "reason": reason, "exit_reason": reason}
                    # 跳過策略訊號，止損優先
                    _append_curve(state, bar)
                    state["last_processed_ts"] = bar_ts
                    continue
            sig = strategy_mod.evaluate(candles[:idx + 1], state["position"], state.setdefault("ctx", {}), params)
            action = sig.get("action") if sig else None
            if action:
                state["pending"] = {"action": action,
                                    "stop_distance": sig.get("stop_distance"),
                                    "stop_mode": sig.get("stop_mode", "intrabar"),
                                    "reason": sig.get("reason") or "",
                                    "exit_reason": "訊號出場" if action == "exit" else None}
        # 4) 資金曲線：這根收盤時的資金（現金 + 未實現損益，以收盤價計）
        _append_curve(state, bar)
        state["last_processed_ts"] = bar_ts
    return state


def _append_curve(state, bar):
    equity = state["equity"]
    pos = state["position"]
    if pos is not None:
        sign = 1 if pos["direction"] == "long" else -1
        equity += sign * (float(bar["close"]) - pos["entry_price"]) * pos["qty"]
    equity = round(equity, 2)
    state["equity_curve"].append({"ts": int(bar["ts"]), "equity": equity})
    # 逐根更新歷史最高資金與最大回撤，存在 state 裡，不受資金曲線截斷/抽樣影響
    peak = max(state.get("peak_equity", state.get("initial_equity", INITIAL_EQUITY)), equity)
    state["peak_equity"] = peak
    if peak > 0:
        dd = (peak - equity) / peak * 100
        state["max_drawdown_pct"] = round(max(state.get("max_drawdown_pct", 0.0), dd), 2)


# ---------- 績效統計 ----------

def calc_stats(state, mark_price=None):
    trades = state.get("trades", [])
    curve = state.get("equity_curve", [])
    initial = state.get("initial_equity", INITIAL_EQUITY)
    equity = state["equity"]
    pos = state.get("position")
    unreal = 0.0
    if pos is not None:
        mp = mark_price if mark_price is not None else (curve[-1]["equity"] if curve else equity)
        # 用標記價算未實現損益（網站顯示用）；若無標記價，用最後收盤價
        if mark_price is not None:
            sign = 1 if pos["direction"] == "long" else -1
            unreal = sign * (mark_price - pos["entry_price"]) * pos["qty"]
            equity = state["equity"] + unreal
        else:
            equity = curve[-1]["equity"] if curve else equity
    wins = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] < 0]
    gross_profit = sum(t["net_pnl"] for t in wins)
    gross_loss = abs(sum(t["net_pnl"] for t in losses))
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (round(gross_profit, 2) if gross_profit > 0 else 0.0)
    # 最大回撤：優先用 state 裡逐根更新的值（資金曲線抽樣後也不會少算）；
    # 舊版 state 沒有該欄位時，才從資金曲線現算。
    if state.get("max_drawdown_pct") is not None:
        mdd = state["max_drawdown_pct"] / 100.0
    else:
        peak, mdd = -1e18, 0.0
        for pt in curve:
            e = pt["equity"]
            peak = max(peak, e)
            if peak > 0:
                mdd = max(mdd, (peak - e) / peak)
    avg_net = round(sum(t["net_pnl"] for t in trades) / len(trades), 2) if trades else 0.0
    avg_gross = round(sum(t["gross_pnl"] for t in trades) / len(trades), 2) if trades else 0.0
    avg_hold = round(sum(t["holding_hours"] for t in trades) / len(trades), 2) if trades else 0.0
    return {
        "equity": round(equity, 2),
        "peak_equity": round(state.get("peak_equity", initial), 2),
        "total_return_pct": round((equity - initial) / initial * 100, 2),
        "win_rate": round(len(wins) / len(trades) * 100, 1) if trades else 0.0,
        "profit_factor": pf,
        "max_drawdown_pct": round(mdd * 100, 2),
        "trades_count": len(trades),
        "avg_net_pnl": avg_net,
        "avg_gross_pnl": avg_gross,
        "avg_holding_hours": avg_hold,
        "unrealized_pnl": round(unreal, 2),
        "wins": len(wins), "losses": len(losses),
    }

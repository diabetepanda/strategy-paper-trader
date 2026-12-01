# -*- coding: utf-8 -*-
"""跌深反彈美股 ETF 組合引擎（kind: etf_portfolio）。
規則與 ~/bt_work/ag_bt71/run71.py 的 simulate_portfolio 完全一致：
- 每格用日線收盤價判斷訊號，隔天開盤價成交。
- 整個組合最多同時持有 max_pos（5）檔，固定等權分倉：每格 = (leverage / max_pos) * cur_eq_open
  （1 倍每格 20%、2 倍每格 40%）。
- 同時有訊號、格子不夠時，依超賣分數由小到大挑（IBS 或 RSI2/100，同分依 cell_id 字典序）。
- 出場永遠先於進場，先釋放格子；雙邊成本各 5bp（0.05%）；不限同標的重複持倉。
- 帳務完全比照 run71.py：
    realized_eq 起始 10000；進場時 notional = (leverage / max_pos) * cur_eq_open、
    entry_fee = notional * cost、units = notional / entry_open；
    收盤 MTM：unr = units * close - notional - entry_fee，eq_eod = realized_eq + sum(unr)；
    出場時：exit_val = units * exit_open * (1 - cost)，pnl = exit_val - notional - entry_fee，
    realized_eq += pnl。
- 第一次執行時從最新已收盤交易日開始往後模擬，不把歷史回測灌成實績。"""
from datetime import datetime, timezone
import math

from engine import INITIAL_EQUITY
from strategies import etf_dip


def date_to_ms(date_str):
    """將 YYYY-MM-DD 轉為該日美股收盤（21:00 UTC）的毫秒時間戳，方便前端繪圖與顯示。"""
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(hour=21, tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def new_etf_account(cfg):
    params = dict(etf_dip.DEFAULT_PARAMS)
    params.update(cfg.get("params", {}))
    return {
        "id": cfg["id"],
        "kind": "etf_portfolio",
        "strategy": cfg.get("strategy", "etf_dip"),
        "symbol": cfg.get("symbol", "美股 ETF 組合"),
        "timeframe": cfg.get("timeframe", "1D"),
        "currency": "USD",
        "params": params,
        "equity": INITIAL_EQUITY,  # realized_eq（與 run71.py 一致）
        "initial_equity": INITIAL_EQUITY,
        "positions": {},  # cell_id -> pos dict
        "pending_exits": {},  # cell_id -> "signal" | "max_hold"
        "pending_entries": [],  # list of [score_float, cell_id]
        "trades": [],
        "equity_curve": [],
        "peak_equity": INITIAL_EQUITY,
        "max_drawdown_pct": 0.0,
        "start_date": None,
        "last_processed_date": None,
        "last_processed_ts": None,
        "today_signals": None,
        "skipped_tickers": [],
        "blown": False,
    }


def _exit_reason_zh(reason):
    if reason == "signal":
        return "訊號出場"
    if reason == "max_hold":
        return "持有到期"
    return str(reason)


def _cell_meta_map(cells):
    return {c["cell_id"]: c for c in cells}


def _build_today_signals(d, state, strat_sigs, cells_map, max_pos):
    """產生網站「今天的訊號」顯示用結構（隔天開盤預計執行的出場與進場）。"""
    exits = []
    for cid, reason in sorted(state.get("pending_exits", {}).items()):
        meta = cells_map.get(cid, {})
        exits.append({
            "cell_id": cid,
            "market": meta.get("market", strat_sigs.get(cid, {}).get("market", "")),
            "strategy": meta.get("strategy", ""),
            "reason": _exit_reason_zh(reason),
        })

    # 預計明天開盤前空出的格子數（出場先釋放格子）
    remaining_after_exits = max(0, len(state.get("positions", {})) - len(exits))
    avail_slots = max(0, max_pos - remaining_after_exits)

    entries = []
    for idx, item in enumerate(state.get("pending_entries", []), 1):
        sc_val, cid = item[0], item[1]
        meta = cells_map.get(cid, {})
        entries.append({
            "rank": idx,
            "cell_id": cid,
            "market": meta.get("market", strat_sigs.get(cid, {}).get("market", "")),
            "strategy": meta.get("strategy", ""),
            "score": round(float(sc_val), 4) if sc_val is not None and sc_val < 900 else None,
            "will_fill": idx <= avail_slots,
        })

    return {
        "date": d,
        "avail_slots": avail_slots,
        "exits": exits,
        "entries": entries,
    }


def process_etf_bars(state, data_map, cells=None, eval_start=None):
    """逐日處理美股 ETF 日線。
    - eval_start=None（實盤紙上模擬預設）：
      若 last_processed_date 為 None，只從最新已收盤交易日 calendar[-1] 起跑，
      記錄起始權益 10000 並計算當日收盤訊號（隔天開盤成交），不灌入歷史回測。
    - eval_start="YYYY-MM-DD"（本機 60 天模擬驗收或回測核對用）：
      從 >= eval_start 的所有交易日逐日推進。"""
    cells = cells if cells is not None else etf_dip.CELLS_V2
    cells_map = _cell_meta_map(cells)
    params = state["params"]
    leverage = float(params.get("leverage", 1.0))
    max_pos = int(params.get("max_pos", 5))
    cost = float(params.get("cost_bps", 5.0)) / 10000.0

    # 1. 對所有有資料的標的預先算指標與每格訊號
    ind_map = {t: etf_dip.precompute_indicators(bars) for t, bars in data_map.items() if bars}
    strat_sigs = {}
    all_dates = set()
    for item in cells:
        cid = item["cell_id"]
        mkt = item["market"]
        if mkt not in ind_map:
            continue
        ind = ind_map[mkt]
        esig, xsig, mh, score = etf_dip.build_signals(ind, item["strategy"], item["params"])
        dates_mkt = ind["dates"]
        if eval_start:
            all_dates.update(d for d in dates_mkt if d >= eval_start)
        else:
            all_dates.update(dates_mkt)
        strat_sigs[cid] = {
            "market": mkt,
            "strategy": item["strategy"],
            "max_hold": mh,
            "open": dict(zip(dates_mkt, ind["open"])),
            "close": dict(zip(dates_mkt, ind["close"])),
            "esig": dict(zip(dates_mkt, esig)),
            "xsig": dict(zip(dates_mkt, xsig)),
            "score": dict(zip(dates_mkt, score)),
        }

    calendar = sorted(all_dates)
    if not calendar:
        return state

    last_d = state.get("last_processed_date")
    if last_d is None:
        if eval_start:
            new_dates = [d for d in calendar if d >= eval_start]
        else:
            new_dates = [calendar[-1]]
    else:
        new_dates = [d for d in calendar if d > last_d]

    if not new_dates:
        return state

    if state.get("start_date") is None:
        state["start_date"] = new_dates[0]

    positions = state["positions"]
    pending_exits = state["pending_exits"]
    pending_entries = state["pending_entries"]

    for d in new_dates:
        ts_d = date_to_ms(d)
        if state.get("blown"):
            state["equity_curve"].append({"ts": ts_d, "date": d, "equity": 0.0})
            state["last_processed_date"] = d
            state["last_processed_ts"] = ts_d
            continue

        # 1. Execute pending exits at Open[d]
        to_remove = []
        for cid, reason in list(pending_exits.items()):
            if cid not in positions:
                pending_exits.pop(cid, None)
                continue
            s = strat_sigs.get(cid)
            if s is None or d not in s["open"]:
                continue  # market missing/closed on this date, wait for next open
            pos = positions[cid]
            exit_px = s["open"][d]
            exit_fee = pos["units"] * exit_px * cost
            exit_val = pos["units"] * exit_px * (1.0 - cost)
            pnl = exit_val - pos["notional"] - pos["entry_fee"]
            gross_pnl = pos["units"] * (exit_px - pos["entry_open"])
            trade_ret = pnl / pos["notional"] if pos["notional"] > 0 else 0.0
            state["equity"] += pnl
            state["trades"].append({
                "cell_id": cid,
                "coin": s["market"],
                "market": s["market"],
                "strategy": s["strategy"],
                "direction": "long",
                "entry_date": pos["entry_date"],
                "exit_date": d,
                "entry_ts": date_to_ms(pos["entry_date"]),
                "exit_ts": ts_d,
                "entry_price": round(pos["entry_open"], 6),
                "exit_price": round(exit_px, 6),
                "qty": round(pos["units"], 6),
                "notional": round(pos["notional"], 2),
                "gross_pnl": round(gross_pnl, 6),
                "fee": round(pos["entry_fee"] + exit_fee, 6),
                "funding": 0.0,
                "net_pnl": round(pnl, 6),
                "ret_pct": round(trade_ret * 100.0, 4),
                "hold_days": int(pos["hold_days"]),
                "holding_hours": int(pos["hold_days"]) * 24,
                "exit_reason": _exit_reason_zh(reason),
                "exit_reason_raw": reason,
            })
            to_remove.append(cid)
            pending_exits.pop(cid, None)
        for cid in to_remove:
            positions.pop(cid, None)

        # 2. Compute current equity at Open[d]
        unr_open = 0.0
        for cid, pos in positions.items():
            s = strat_sigs.get(cid)
            px = s["open"].get(d, pos["last_close"]) if s else pos["last_close"]
            unr_open += pos["units"] * px - pos["notional"] - pos["entry_fee"]
        cur_eq_open = state["equity"] + unr_open

        if cur_eq_open <= 0.0:
            state["blown"] = True
            state["equity_curve"].append({"ts": ts_d, "date": d, "equity": 0.0})
            state["max_drawdown_pct"] = 100.0
            state["last_processed_date"] = d
            state["last_processed_ts"] = ts_d
            continue

        # 3. Execute pending entries at Open[d]
        if pending_entries:
            avail_slots = max(0, max_pos - len(positions))
            if avail_slots > 0:
                cands = []
                for sc, cid in pending_entries:
                    if cid in positions:
                        continue
                    s = strat_sigs.get(cid)
                    if s is None or d not in s["open"]:
                        continue
                    sc_val = float(sc) if (sc is not None and not math.isnan(sc)) else 999.0
                    cands.append((sc_val, cid))
                cands.sort(key=lambda x: (x[0], x[1]))
                chosen = cands[:avail_slots]
                if chosen:
                    slot_notional = (leverage / float(max_pos)) * cur_eq_open
                    for _, cid in chosen:
                        s = strat_sigs[cid]
                        entry_px = s["open"][d]
                        entry_fee = slot_notional * cost
                        units = slot_notional / entry_px
                        positions[cid] = {
                            "cell_id": cid,
                            "market": s["market"],
                            "strategy": s["strategy"],
                            "max_hold": s["max_hold"],
                            "entry_date": d,
                            "entry_ts": ts_d,
                            "entry_open": entry_px,
                            "notional": slot_notional,
                            "units": units,
                            "entry_fee": entry_fee,
                            "hold_days": 0,
                            "last_close": entry_px,
                        }
            pending_entries = []
            state["pending_entries"] = pending_entries

        # 4. End-of-day MTM at Close[d]
        unr_close = 0.0
        for cid, pos in positions.items():
            s = strat_sigs.get(cid)
            if s and d in s["close"]:
                px = s["close"][d]
                pos["last_close"] = px
                pos["hold_days"] += 1
            else:
                px = pos["last_close"]
            unr_close += pos["units"] * px - pos["notional"] - pos["entry_fee"]

        eq_eod = state["equity"] + unr_close
        if eq_eod <= 0.0:
            state["blown"] = True
            eq_eod = 0.0

        eq_rounded = round(eq_eod, 2)
        state["equity_curve"].append({"ts": ts_d, "date": d, "equity": eq_rounded})
        peak = max(state.get("peak_equity", state.get("initial_equity", INITIAL_EQUITY)), eq_rounded)
        state["peak_equity"] = peak
        if peak > 0:
            dd = (peak - eq_rounded) / peak * 100.0
            state["max_drawdown_pct"] = round(max(state.get("max_drawdown_pct", 0.0), dd), 2)

        state["last_processed_date"] = d
        state["last_processed_ts"] = ts_d

        if state.get("blown"):
            state["pending_exits"] = {}
            state["pending_entries"] = []
            state["today_signals"] = {"date": d, "avail_slots": 0, "exits": [], "entries": []}
            continue

        # 5. Evaluate signals at Close[d] for next trading day
        for cid, pos in positions.items():
            if cid in pending_exits:
                continue
            s = strat_sigs.get(cid)
            if s is None or d not in s["close"]:
                continue
            if s["xsig"].get(d, False):
                pending_exits[cid] = "signal"
            elif pos["hold_days"] >= s["max_hold"]:
                pending_exits[cid] = "max_hold"

        next_entries = []
        for item in cells:
            cid = item["cell_id"]
            if cid in positions:
                continue
            s = strat_sigs.get(cid)
            if s is None:
                continue
            if d in s["close"] and s["esig"].get(d, False):
                sc = s["score"].get(d)
                sc_val = float(sc) if (sc is not None and not math.isnan(sc)) else 999.0
                next_entries.append([sc_val, cid])
        next_entries.sort(key=lambda x: (x[0], x[1]))
        pending_entries = next_entries
        state["pending_entries"] = pending_entries
        state["today_signals"] = _build_today_signals(d, state, strat_sigs, cells_map, max_pos)

    return state


def calc_etf_stats(state):
    """計算網站顯示用績效統計（含勝率、PF、累計報酬、最大回撤、每月開單數）。"""
    trades = state.get("trades", [])
    initial = float(state.get("initial_equity", INITIAL_EQUITY))
    positions = state.get("positions", {})

    unr = 0.0
    total_notional = 0.0
    for pos in positions.values():
        px = float(pos.get("last_close", pos["entry_open"]))
        unr += pos["units"] * px - pos["notional"] - pos["entry_fee"]
        total_notional += pos["units"] * px

    equity = max(0.0, state["equity"] + unr) if not state.get("blown") else 0.0
    wins = [t for t in trades if t["net_pnl"] > 0]
    losses = [t for t in trades if t["net_pnl"] < 0]
    gross_profit = sum(t["net_pnl"] for t in wins)
    gross_loss = abs(sum(t["net_pnl"] for t in losses))
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 0 else (round(gross_profit, 2) if gross_profit > 0 else 0.0)
    avg_net = round(sum(t["net_pnl"] for t in trades) / len(trades), 2) if trades else 0.0
    avg_gross = round(sum(t["gross_pnl"] for t in trades) / len(trades), 2) if trades else 0.0
    avg_hold_days = round(sum(t["hold_days"] for t in trades) / len(trades), 2) if trades else 0.0

    # 每月開單數：依模擬涵蓋天數（至少 1 個交易日），若已超過 1 個月則按實際月數算，不足 1 個月按實際交易數換算月均
    curve = state.get("equity_curve", [])
    tpm = 0.0
    if trades and len(curve) >= 2:
        d0 = datetime.strptime(curve[0]["date"], "%Y-%m-%d")
        d1 = datetime.strptime(curve[-1]["date"], "%Y-%m-%d")
        months = max((d1 - d0).days / 30.4375, 1.0 / 30.4375)
        tpm = round(len(trades) / months, 2)
    elif trades:
        tpm = float(len(trades))

    total_lev = round(total_notional / equity, 4) if equity > 0 and positions else 0.0

    return {
        "equity": round(equity, 2),
        "peak_equity": round(state.get("peak_equity", initial), 2),
        "total_return_pct": round((equity - initial) / initial * 100.0, 2),
        "win_rate": round(len(wins) / len(trades) * 100.0, 1) if trades else 0.0,
        "profit_factor": pf,
        "max_drawdown_pct": round(state.get("max_drawdown_pct", 0.0), 2),
        "trades_count": len(trades),
        "trades_per_month": tpm,
        "avg_net_pnl": avg_net,
        "avg_gross_pnl": avg_gross,
        "avg_hold_days": avg_hold_days,
        "avg_holding_hours": round(avg_hold_days * 24.0, 1),
        "unrealized_pnl": round(unr, 2),
        "total_leverage": total_lev,
        "positions_count": len(positions),
    }


def etf_positions_view(state):
    """網站顯示用的 ETF 目前持倉 list（標的、進場日、進場價、目前損益、持有天數）。"""
    out = []
    for cid, pos in state.get("positions", {}).items():
        px = float(pos.get("last_close", pos["entry_open"]))
        unreal = pos["units"] * px - pos["notional"] - pos["entry_fee"]
        unreal_pct = (unreal / pos["notional"] * 100.0) if pos["notional"] > 0 else 0.0
        out.append({
            "cell_id": cid,
            "coin": pos["market"],
            "market": pos["market"],
            "strategy": pos.get("strategy", ""),
            "direction": "long",
            "entry_date": pos["entry_date"],
            "entry_ts": pos.get("entry_ts", date_to_ms(pos["entry_date"])),
            "entry_price": round(pos["entry_open"], 4),
            "qty": round(pos["units"], 4),
            "notional": round(pos["notional"], 2),
            "mark_price": round(px, 4),
            "unrealized_pnl": round(unreal, 2),
            "unrealized_pct": round(unreal_pct, 2),
            "hold_days": int(pos.get("hold_days", 0)),
            "max_hold": int(pos.get("max_hold", 0)),
        })
    out.sort(key=lambda p: (p["entry_date"], p["market"], p["cell_id"]))
    return out

# -*- coding: utf-8 -*-
"""主程式：每小時跑一次（Actions + cron-job.org 觸發）。
流程：讀 strategies.yaml → 讀 data/state.json（沒有就新建）→ 每帳戶抓暖機 K 線
（4H 至少 600 根、1H 至少 600 根，才算得出 EMA200）+ 新 K 線 → 引擎逐根處理
→ 抓標記價算未實現損益、抓資金費率 → 寫 data/state.json、data/summary.json，
並同步一份 summary.json 到 docs/data/summary.json 供網站讀取。
只用 OKX 公開 API，不需要任何金鑰。重複執行不會重複開單。"""
import json
import os
import sys
import time
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from config import load_accounts  # noqa: E402
from engine import new_account, process_candles, calc_stats, backfill_peak_drawdown, downsample_equity_curve  # noqa: E402
from strategies import load_strategy  # noqa: E402
import okx  # noqa: E402

DATA_DIR = os.path.join(BASE, "data")
DOCS_DATA_DIR = os.path.join(BASE, "docs", "data")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
SUMMARY_PATH = os.path.join(DATA_DIR, "summary.json")
WARMUP = 600


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load_state():
    if os.path.exists(STATE_PATH):
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"version": 1, "created_at": now_iso(), "updated_at": now_iso(), "accounts": {}}


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def main():
    accounts_cfg = load_accounts()
    state = load_state()
    state.setdefault("accounts", {})
    summary_accounts = []
    errors = []

    for cfg in accounts_cfg:
        aid = cfg["id"]
        acct = state["accounts"].get(aid)
        if acct is None:
            acct = new_account(cfg)
            state["accounts"][aid] = acct
        mod = load_strategy(cfg["strategy"])
        bar = cfg["timeframe"]
        # 舊版 state 沒有 peak/max_drawdown 欄位時，先從現有資金曲線補算
        backfill_peak_drawdown(acct)
        candles_count = 0
        warmup_ok = False
        try:
            # 暖機 + 新 K 線：往回抓 600 根（含已處理過的，引擎會從 last_processed_ts 接著跑）
            candles = okx.fetch_candles_back(cfg["symbol"], bar, WARMUP)
            candles_count = len(candles)
            # 暖機是否足夠：K 線要抓滿 600 根，EMA200 策略還要至少 202 根
            warmup_ok = candles_count >= WARMUP
            print(f"[{aid}] 抓到 K 線 {candles_count} 根，暖機{'足夠' if warmup_ok else '不足'}")
            # 再抓最新一頁，補上 history 分頁可能漏掉的最新已收盤根
            try:
                latest = okx.fetch_candles(cfg["symbol"], bar, limit=10)
                seen = {c["ts"] for c in candles}
                candles = sorted(candles + [c for c in latest if c["ts"] not in seen],
                                 key=lambda c: c["ts"])
            except Exception as e:  # noqa: BLE001
                print(f"[{aid}] 補最新 K 線失敗（用暖機資料繼續）: {e}")
            # 資金費率（最近 100 筆結算）
            funding_map = {}
            try:
                for r in okx.fetch_funding_rates(cfg["symbol"], limit=100):
                    funding_map[r["fundingTime"]] = r["fundingRate"]
            except Exception as e:  # noqa: BLE001
                print(f"[{aid}] 資金費率抓不到（先當 0）: {e}")
            process_candles(acct, candles, mod, funding_map=funding_map)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{aid}: {e}")
            print(f"[{aid}] 處理失敗: {e}")
            continue

        # 標記價（算未實現損益用；抓不到就用最後收盤價）
        mark = None
        try:
            mark = okx.fetch_mark_price(cfg["symbol"])
        except Exception as e:  # noqa: BLE001
            print(f"[{aid}] 標記價抓不到: {e}")
        stats = calc_stats(acct, mark_price=mark)
        pos = acct.get("position")
        pos_view = None
        if pos is not None:
            sign = 1 if pos["direction"] == "long" else -1
            mp = mark if mark is not None else pos["entry_price"]
            unreal = sign * (mp - pos["entry_price"]) * pos["qty"] if mark is not None else 0.0
            r = pos.get("r") or 0.0
            pos_view = {
                "direction": pos["direction"], "entry_price": pos["entry_price"],
                "entry_ts": pos["entry_ts"], "qty": round(pos["qty"], 6),
                "notional": round(pos["qty"] * pos["entry_price"], 2),
                "mark_price": mark, "unrealized_pnl": round(unreal, 2),
                "unrealized_pct": round(unreal / (pos["qty"] * pos["entry_price"]) * 100, 2) if pos["qty"] > 0 else 0.0,
                "stop_price": pos["stop_price"], "initial_stop": pos["initial_stop"],
                "take_profit": "訊號出場",
                "r_current": round((sign * (mp - pos["entry_price"]) / r), 2) if r > 0 and mark is not None else 0.0,
                "breakeven_active": pos["breakeven_active"],
                "funding_total": round(pos.get("funding_total", 0.0), 4),
            }
        summary_accounts.append({
            "id": aid, "strategy": cfg["strategy"], "strategy_name": mod.STRATEGY_NAME,
            "symbol": cfg["symbol"], "timeframe": bar,
            "rules_zh": mod.RULES_ZH,
            "equity": stats["equity"], "total_return_pct": stats["total_return_pct"],
            "win_rate": stats["win_rate"], "profit_factor": stats["profit_factor"],
            "max_drawdown_pct": stats["max_drawdown_pct"],
            "trades_count": stats["trades_count"],
            "avg_net_pnl": stats["avg_net_pnl"], "avg_gross_pnl": stats["avg_gross_pnl"],
            "avg_holding_hours": stats["avg_holding_hours"],
            "position": pos_view,
            "position_status": ("多" if pos and pos["direction"] == "long" else
                                "空" if pos and pos["direction"] == "short" else "空手"),
            "mark_price": mark,
            "trades": acct.get("trades", []),
            "equity_curve": acct.get("equity_curve", []),
            "last_processed_ts": acct.get("last_processed_ts"),
            "candles_count": candles_count,
            "warmup_ok": warmup_ok,
            "peak_equity": acct.get("peak_equity"),
        })
        # 資金曲線縮小檔案：抽樣保留（最近 500 點全留，較舊的每 6 點留 1 點，
        # 並保留舊資料最高點），不是直接砍掉舊資料；最大回撤已另存 state，不受影響
        if len(acct["equity_curve"]) > 2000:
            acct["equity_curve"] = downsample_equity_curve(acct["equity_curve"])

    state["updated_at"] = now_iso()
    summary = {"updated_at": now_iso(), "initial_equity": 10000,
               "disclaimer": "本站僅為紙上模擬交易，不是真實下單，也不構成任何投資建議。",
               "accounts": summary_accounts, "errors": errors}
    save_json(STATE_PATH, state)
    save_json(SUMMARY_PATH, summary)
    save_json(os.path.join(DOCS_DATA_DIR, "summary.json"), summary)
    print(f"完成：{len(summary_accounts)}/{len(accounts_cfg)} 個帳戶，更新時間 {summary['updated_at']}")
    if errors:
        print("錯誤：" + "; ".join(errors))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

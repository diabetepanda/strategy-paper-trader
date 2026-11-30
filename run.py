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
from indicators import synthesize_12h_utc  # noqa: E402
from strategies import load_strategy  # noqa: E402
import okx  # noqa: E402
import portfolio as portfolio_mod  # noqa: E402
from strategies.g1l_keltner import STRATEGY_NAME as G1L_NAME, RULES_ZH as G1L_RULES  # noqa: E402

DATA_DIR = os.path.join(BASE, "data")
DOCS_DATA_DIR = os.path.join(BASE, "docs", "data")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
SUMMARY_PATH = os.path.join(DATA_DIR, "summary.json")
WARMUP = 600
WARMUP_12H = 100  # G1L 12H：每幣抓 100 根 12H（50 天）就夠 EMA15 / ATR20 暖機、
# 成交額排名要 60 根。12H 用 1H 合成（見 indicators.synthesize_12h_utc），
# 所以每幣要抓 100×12 = 1200 根 1H。
WARMUP_12H_1H = WARMUP_12H * 12
# 大盤濾網 EMA150 的日線暖機：至少 600 根，留 50 根餘裕所以抓 650 根。
# 為什麼不能只抓 200 根：EMA 的種子是前 150 根收盤價的平均，之後每根只更新一點點
# （權重 2/151）。只抓 200 根時，種子之後只更新了 50 次，舊的種子還佔很大比重，
# EMA 會偏掉。用公開 API 對過：200 根算出來的 EMA150 約 71,407，600 根約 73,433，
# 差約 2,026（約 2.8%），濾網開關可能因此判錯。抓 650 根時種子之後更新了 500 次，
# 種子殘留權重只剩 (149/151)^500 ≈ 0.1%，誤差可以忽略。
WARMUP_BTC_DAILY = 650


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


def merge_latest(candles, latest):
    """把 /market/candles 最新一頁補進 history-candles 抓回的 K 線：去掉重複 ts、依時間排序。
    history-candles 有時會漏掉最新一根已收盤 K 線（尤其 12H 剛收盤、1H 還沒湊滿 12 根時），
    沒補的話整根 12H 會因為缺 1H 而被當成未完成丟掉。純函數，好測試。"""
    seen = {c["ts"] for c in candles}
    merged = list(candles) + [c for c in latest if c["ts"] not in seen]
    merged.sort(key=lambda c: c["ts"])
    return merged


def run_portfolio_account(cfg, state, errors):
    """G1L 多幣組合帳戶（kind: portfolio）：40 個幣各抓 1200 根 1H K 線、
    合成 100 根 UTC 12H K 線（OKX 原生 12H 是按 UTC+8 對齊的，不能直接用），
    BTC 日線 200 根（大盤濾網 EMA150 用），再抓各幣資金費率，交給 portfolio 引擎。
    某幣在 OKX 下架或抓不到就跳過，記進 skipped_coins 在網站註明。
    回傳 summary 的一筆 dict，失敗回傳 None（錯誤記進 errors）。"""
    aid = cfg["id"]
    coins = [c.strip() for c in str(cfg.get("coins", "")).split(",") if c.strip()]
    cfg2 = dict(cfg)
    cfg2["coins"] = coins
    acct = state["accounts"].get(aid)
    if acct is None:
        acct = portfolio_mod.new_portfolio_account(cfg2)
        state["accounts"][aid] = acct
    backfill_peak_drawdown(acct)
    candles_by_coin = {}
    skipped = []
    for coin in coins:
        try:
            h1 = okx.fetch_candles_back(f"{coin}-USDT-SWAP", "1H", WARMUP_12H_1H)
            # 補最新一頁：history-candles 可能漏掉最新已收盤的 1H，
            # 沒補的話 12H 剛收盤時會湊不滿 12 根、整根被丟掉
            try:
                h1 = merge_latest(h1, okx.fetch_candles(f"{coin}-USDT-SWAP", "1H", limit=30))
            except Exception as e:  # noqa: BLE001
                print(f"[{aid}] {coin} 補最新 1H 失敗（用暖機資料繼續）: {e}")
            cs = synthesize_12h_utc(h1)
            if not cs:
                skipped.append({"coin": coin, "reason": "1H 合不成 12H K 線"})
                continue
            candles_by_coin[coin] = cs
            print(f"[{aid}] {coin} 抓到 1H K 線 {len(h1)} 根 → 合成 UTC 12H K 線 {len(cs)} 根")
        except Exception as e:  # noqa: BLE001
            skipped.append({"coin": coin, "reason": str(e)[:120]})
            print(f"[{aid}] {coin} 跳過: {e}")
        time.sleep(0.2)  # 40 個幣連續抓，留一點間隔，避開 OKX 頻率限制
    if not candles_by_coin:
        errors.append(f"{aid}: 40 個幣都抓不到 K 線")
        return None
    try:
        btc_daily = okx.fetch_candles_back("BTC-USDT-SWAP", "1Dutc", WARMUP_BTC_DAILY)
        # 補最新一頁日線（跟舊帳戶同一招，避免 history-candles 漏掉最新已收盤根）
        try:
            btc_daily = merge_latest(btc_daily, okx.fetch_candles("BTC-USDT-SWAP", "1Dutc", limit=10))
        except Exception as e:  # noqa: BLE001
            print(f"[{aid}] BTC 日線補最新一頁失敗（用暖機資料繼續）: {e}")
    except Exception as e:  # noqa: BLE001
        print(f"[{aid}] BTC 日線抓不到（濾網先當關）: {e}")
        btc_daily = []
    funding_maps = {}
    for coin in candles_by_coin:
        try:
            fmap = {}
            for r in okx.fetch_funding_rates(f"{coin}-USDT-SWAP", limit=100):
                fmap[r["fundingTime"]] = r["fundingRate"]
            funding_maps[coin] = fmap
        except Exception as e:  # noqa: BLE001
            print(f"[{aid}] {coin} 資金費率抓不到（先當 0）: {e}")
        time.sleep(0.1)
    acct["skipped_coins"] = skipped
    try:
        portfolio_mod.process_new_bars(acct, candles_by_coin, btc_daily, funding_maps)
    except Exception as e:  # noqa: BLE001
        errors.append(f"{aid}: {e}")
        print(f"[{aid}] 處理失敗: {e}")
        return None
    # 標記價（算未實現損益與總槓桿用；抓不到就用最後收盤價）
    mark_prices = {}
    for coin in acct.get("positions", {}):
        try:
            mark_prices[coin] = okx.fetch_mark_price(f"{coin}-USDT-SWAP")
        except Exception as e:  # noqa: BLE001
            print(f"[{aid}] {coin} 標記價抓不到: {e}")
            cs = candles_by_coin.get(coin)
            if cs:
                mark_prices[coin] = float(cs[-1]["close"])
    stats = portfolio_mod.calc_portfolio_stats(acct, mark_prices)
    counts = [len(cs) for cs in candles_by_coin.values()]
    # 暖機門檻：成交額排名要 60 根、指標要約 50 根，80 根綽綽有餘。
    # （抓 1200 根 1H 合成時，第一個半天常常不完整，所以通常是 99 根不是 100 根。）
    warmup_ok = bool(counts) and min(counts) >= 80
    if len(acct["equity_curve"]) > 2000:
        acct["equity_curve"] = downsample_equity_curve(acct["equity_curve"])
    positions = portfolio_mod.positions_view(acct, mark_prices)
    n_pos = len(positions)
    return {
        "id": aid, "kind": "portfolio", "strategy": cfg["strategy"],
        "strategy_name": G1L_NAME, "symbol": cfg.get("symbol", "多幣組合"),
        "timeframe": cfg.get("timeframe", "12H"), "rules_zh": G1L_RULES,
        "equity": stats["equity"], "total_return_pct": stats["total_return_pct"],
        "win_rate": stats["win_rate"], "profit_factor": stats["profit_factor"],
        "max_drawdown_pct": stats["max_drawdown_pct"],
        "trades_count": stats["trades_count"],
        "avg_net_pnl": stats["avg_net_pnl"], "avg_gross_pnl": stats["avg_gross_pnl"],
        "avg_holding_hours": stats["avg_holding_hours"],
        "position": None, "positions": positions,
        "position_status": f"{n_pos} 個幣持有" if n_pos else "空手",
        "total_leverage": stats["total_leverage"],
        "filter_on": acct.get("filter_on", False), "top30": acct.get("top30", []),
        "skipped_coins": skipped, "universe_count": len(coins),
        "available_coins": len(candles_by_coin),
        "mark_price": None,
        "trades": acct.get("trades", []),
        "equity_curve": acct.get("equity_curve", []),
        "last_processed_ts": acct.get("last_processed_ts"),
        "candles_count": min(counts) if counts else 0,
        "warmup_ok": warmup_ok,
        "peak_equity": acct.get("peak_equity"),
    }


def main():
    accounts_cfg = load_accounts()
    state = load_state()
    state.setdefault("accounts", {})
    summary_accounts = []
    errors = []

    for cfg in accounts_cfg:
        aid = cfg["id"]
        # G1L 多幣組合走自己的引擎（多倉位），不走單倉位引擎
        if cfg.get("kind") == "portfolio":
            try:
                entry = run_portfolio_account(cfg, state, errors)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{aid}: {e}")
                print(f"[{aid}] 處理失敗: {e}")
                continue
            if entry is not None:
                summary_accounts.append(entry)
            continue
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

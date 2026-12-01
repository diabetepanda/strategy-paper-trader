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
from indicators import synthesize_12h  # noqa: E402
from strategies import load_strategy  # noqa: E402
import okx  # noqa: E402
import portfolio as portfolio_mod  # noqa: E402
import etf_data as etf_data_mod  # noqa: E402
import etf_portfolio as etf_portfolio_mod  # noqa: E402
from strategies import etf_dip as etf_dip_mod  # noqa: E402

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
    """多幣組合帳戶（kind: portfolio，G1L / V2X / V2XTP 共用同一套引擎）：
    40 個幣各抓 1200 根 1H K 線、按策略的切法合成 12H K 線（G1L 只有 00 切法；
    V2X 有 00/04/08 三種切法，OKX 原生 12H 是按 UTC+8 對齊的，不能直接用），
    BTC 日線 650 根（大盤濾網 EMA150 用），V2X 還要 ETH 日線 650 根（山寨季濾網用），
    再抓各幣資金費率，交給 portfolio 引擎。
    某幣在 OKX 下架或抓不到就跳過，記進 skipped_coins 在網站註明。
    回傳 summary 的一筆 dict，失敗回傳 None（錯誤記進 errors）。"""
    aid = cfg["id"]
    strat_mod = load_strategy(cfg["strategy"])
    coins = [c.strip() for c in str(cfg.get("coins", "")).split(",") if c.strip()]
    cfg2 = dict(cfg)
    cfg2["coins"] = coins
    acct = state["accounts"].get(aid)
    if acct is None:
        acct = portfolio_mod.new_portfolio_account(cfg2)
        state["accounts"][aid] = acct
    backfill_peak_drawdown(acct)
    # 切法：G1L 只有 ["00"]，V2X 是 ["00", "04", "08"]；切法 offset 由策略模組定義
    slices = [s.strip() for s in str(acct["params"].get("slices", "00")).split(",") if s.strip()]
    offsets = getattr(strat_mod, "SLICE_OFFSETS", {}) or {}
    series = {}  # 持倉鍵 -> 12H K 線；單一切法時鍵就是幣名（G1L 和改版前一樣）
    turnover_hist = None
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
            made = {}
            for sl in slices:
                cs = synthesize_12h(h1, offsets.get(sl, int(sl)))
                if cs:
                    made[sl] = cs
            if not made:
                skipped.append({"coin": coin, "reason": "1H 合不成 12H K 線"})
                continue
            for sl, cs in made.items():
                key = coin if len(slices) == 1 and sl == "00" else f"{coin}@{sl}"
                series[key] = cs
            print(f"[{aid}] {coin} 抓到 1H K 線 {len(h1)} 根 → 合成 12H K 線 "
                  + "、".join(f"{sl} 切法 {len(made[sl])} 根" for sl in made))
        except Exception as e:  # noqa: BLE001
            skipped.append({"coin": coin, "reason": str(e)[:120]})
            print(f"[{aid}] {coin} 跳過: {e}")
        time.sleep(0.2)  # 40 個幣連續抓，留一點間隔，避開 OKX 頻率限制
    if not series:
        errors.append(f"{aid}: 40 個幣都抓不到 K 線")
        return None
    # 成交額排名用 00 切法的 K 線算（每種切法涵蓋同一段 30 天，用一種就夠，不重複計算）
    if len(slices) > 1:
        turnover_hist = {}
        for coin in coins:
            cs = series.get(coin + "@00") or series.get(coin)
            if cs:
                turnover_hist[coin] = cs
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
    # 山寨季濾網要 ETH 日線（只有提供 altseason_ok 的策略才抓，G1L 不抓）
    eth_daily = None
    if hasattr(strat_mod, "altseason_ok"):
        try:
            eth_daily = okx.fetch_candles_back("ETH-USDT-SWAP", "1Dutc", WARMUP_BTC_DAILY)
            try:
                eth_daily = merge_latest(eth_daily, okx.fetch_candles("ETH-USDT-SWAP", "1Dutc", limit=10))
            except Exception as e:  # noqa: BLE001
                print(f"[{aid}] ETH 日線補最新一頁失敗（用暖機資料繼續）: {e}")
        except Exception as e:  # noqa: BLE001
            print(f"[{aid}] ETH 日線抓不到（山寨季濾網先當關）: {e}")
            eth_daily = []
    funding_maps = {}
    for coin in coins:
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
        portfolio_mod.process_new_bars(acct, series, btc_daily, funding_maps,
                                       eth_daily_candles=eth_daily,
                                       turnover_hist=turnover_hist, strat=strat_mod)
    except Exception as e:  # noqa: BLE001
        errors.append(f"{aid}: {e}")
        print(f"[{aid}] 處理失敗: {e}")
        return None
    # 標記價（算未實現損益與總槓桿用；抓不到就用最後收盤價）
    mark_prices = {}
    for key, pos in acct.get("positions", {}).items():
        coin = pos.get("coin", key.split("@")[0])
        if coin in mark_prices:
            continue
        try:
            mark_prices[coin] = okx.fetch_mark_price(f"{coin}-USDT-SWAP")
        except Exception as e:  # noqa: BLE001
            print(f"[{aid}] {coin} 標記價抓不到: {e}")
            cs = series.get(key)
            if cs:
                mark_prices[coin] = float(cs[-1]["close"])
    stats = portfolio_mod.calc_portfolio_stats(acct, mark_prices)
    counts = [len(cs) for cs in series.values()]
    # 暖機門檻：成交額排名要 60 根、指標要約 50 根，80 根綽綽有餘。
    # （抓 1200 根 1H 合成時，第一個半天常常不完整，所以通常是 99 根不是 100 根。）
    warmup_ok = bool(counts) and min(counts) >= 80
    if len(acct["equity_curve"]) > 2000:
        acct["equity_curve"] = downsample_equity_curve(acct["equity_curve"])
    positions = portfolio_mod.positions_view(acct, mark_prices)
    n_pos = len(positions)
    params = acct["params"]
    if callable(getattr(strat_mod, "strategy_name", None)):
        strat_name = strat_mod.strategy_name(params)
    else:
        strat_name = strat_mod.STRATEGY_NAME
    if callable(getattr(strat_mod, "rules_zh", None)):
        rules = strat_mod.rules_zh(params)
    else:
        rules = strat_mod.RULES_ZH
    return {
        "id": aid, "kind": "portfolio", "strategy": cfg["strategy"],
        "strategy_name": strat_name, "symbol": cfg.get("symbol", "多幣組合"),
        "timeframe": cfg.get("timeframe", "12H"), "rules_zh": rules,
        "equity": stats["equity"], "total_return_pct": stats["total_return_pct"],
        "win_rate": stats["win_rate"], "profit_factor": stats["profit_factor"],
        "max_drawdown_pct": stats["max_drawdown_pct"],
        "trades_count": stats["trades_count"],
        "avg_net_pnl": stats["avg_net_pnl"], "avg_gross_pnl": stats["avg_gross_pnl"],
        "avg_holding_hours": stats["avg_holding_hours"],
        "position": None, "positions": positions,
        "position_status": (f"{n_pos} 個子倉持有" if n_pos and len(slices) > 1 else
                            f"{n_pos} 個幣持有" if n_pos else "空手"),
        "total_leverage": stats["total_leverage"],
        "filter_on": acct.get("filter_on", False), "top30": acct.get("top30", []),
        "altseason_on": acct.get("altseason_on"),
        "funding_status": acct.get("funding_status", {}),
        "skipped_coins": skipped, "universe_count": len(coins),
        "available_coins": len([c for c in coins if any(k == c or k.startswith(c + "@") for k in series)]),
        "mark_price": None,
        "trades": acct.get("trades", []),
        "equity_curve": acct.get("equity_curve", []),
        "last_processed_ts": acct.get("last_processed_ts"),
        "candles_count": min(counts) if counts else 0,
        "warmup_ok": warmup_ok,
        "peak_equity": acct.get("peak_equity"),
    }


def run_etf_portfolio_account(cfg, state, errors, etf_cache):
    """美股 ETF 跌深反彈組合帳戶（kind: etf_portfolio）：
    每個美股交易日收盤後透過 yfinance 抓 16 檔美股 ETF 還原日線（auto_adjust=True），
    1 倍與 2 倍共用同一批抓回來的資料（etf_cache）。
    若今天已處理過最新已收盤美股交易日，直接沿用現有狀態不重複抓。
    若 yfinance 抓不到資料，跳過當天並記錄，不讓整個流程失敗。"""
    aid = cfg["id"]
    acct = state["accounts"].get(aid)
    if acct is None:
        acct = etf_portfolio_mod.new_etf_account(cfg)
        state["accounts"][aid] = acct
    backfill_peak_drawdown(acct)

    target_date = etf_data_mod.latest_closed_us_date()
    force_etf = os.environ.get("FORCE_ETF") == "1"
    already_done = (
        acct.get("last_processed_date") is not None
        and acct["last_processed_date"] >= target_date
        and not force_etf
    )

    if not already_done:
        if "data_map" not in etf_cache:
            try:
                data_map, skipped = etf_data_mod.fetch_etf_daily(
                    etf_dip_mod.TICKERS_V2, period="2y", max_date=target_date
                )
            except Exception as e:  # noqa: BLE001
                data_map, skipped = {}, [{"ticker": "ALL", "reason": str(e)[:120]}]
            etf_cache["data_map"] = data_map
            etf_cache["skipped"] = skipped
        data_map = etf_cache["data_map"]
        skipped = etf_cache["skipped"]
        acct["skipped_tickers"] = skipped

        if not data_map:
            msg = f"{aid}: yfinance 抓不到美股 ETF 日線資料，跳過本次更新（目標日 {target_date}）"
            errors.append(msg)
            print(f"[{aid}] {msg}")
        else:
            try:
                etf_portfolio_mod.process_etf_bars(acct, data_map)
                print(
                    f"[{aid}] 美股 ETF 組合處理完成：已抓到 {len(data_map)}/{len(etf_dip_mod.TICKERS_V2)} 檔，"
                    f"最後處理日 {acct.get('last_processed_date')}，目前持倉 {len(acct.get('positions', {}))} 檔"
                )
            except Exception as e:  # noqa: BLE001
                errors.append(f"{aid}: {e}")
                print(f"[{aid}] 處理失敗（保留先前狀態）: {e}")
    else:
        print(f"[{aid}] 已處理至 {acct.get('last_processed_date')}（目標日 {target_date}），略過重複抓取")

    if len(acct.get("equity_curve", [])) > 2000:
        acct["equity_curve"] = downsample_equity_curve(acct["equity_curve"])

    stats = etf_portfolio_mod.calc_etf_stats(acct)
    positions = etf_portfolio_mod.etf_positions_view(acct)
    params = acct["params"]
    max_pos = int(params.get("max_pos", 5))
    n_pos = len(positions)
    sig = acct.get("today_signals") or {}
    n_entries = len(sig.get("entries") or [])
    n_exits = len(sig.get("exits") or [])
    if n_pos:
        pos_status = f"{n_pos} / {max_pos} 檔持有"
    elif n_entries:
        pos_status = f"空手 · 今日買進訊號 {n_entries} 筆"
    else:
        pos_status = "空手"

    available_cnt = len(etf_dip_mod.TICKERS_V2) - len(acct.get("skipped_tickers") or [])
    return {
        "id": aid,
        "kind": "etf_portfolio",
        "strategy": cfg["strategy"],
        "strategy_name": etf_dip_mod.strategy_name(params),
        "symbol": cfg.get("symbol", "美股 ETF 組合"),
        "timeframe": cfg.get("timeframe", "1D"),
        "currency": "USD",
        "rules_zh": etf_dip_mod.rules_zh(params),
        "backtest_ref": etf_dip_mod.backtest_ref(params),
        "equity": stats["equity"],
        "total_return_pct": stats["total_return_pct"],
        "win_rate": stats["win_rate"],
        "profit_factor": stats["profit_factor"],
        "max_drawdown_pct": stats["max_drawdown_pct"],
        "trades_count": stats["trades_count"],
        "trades_per_month": stats["trades_per_month"],
        "avg_net_pnl": stats["avg_net_pnl"],
        "avg_gross_pnl": stats["avg_gross_pnl"],
        "avg_hold_days": stats["avg_hold_days"],
        "avg_holding_hours": stats["avg_holding_hours"],
        "position": None,
        "positions": positions,
        "position_status": pos_status,
        "total_leverage": stats["total_leverage"],
        "max_pos": max_pos,
        "leverage_target": float(params.get("leverage", 1.0)),
        "today_signals": acct.get("today_signals"),
        "start_date": acct.get("start_date"),
        "last_processed_date": acct.get("last_processed_date"),
        "skipped_tickers": acct.get("skipped_tickers", []),
        "universe_count": len(etf_dip_mod.TICKERS_V2),
        "available_tickers": max(0, available_cnt),
        "cells_count": len(etf_dip_mod.CELLS_V2),
        "mark_price": None,
        "trades": acct.get("trades", []),
        "equity_curve": acct.get("equity_curve", []),
        "last_processed_ts": acct.get("last_processed_ts"),
        "warmup_ok": True,
        "peak_equity": acct.get("peak_equity"),
    }


def main():
    accounts_cfg = load_accounts()
    state = load_state()
    state.setdefault("accounts", {})
    summary_accounts = []
    errors = []
    etf_cache = {}

    for cfg in accounts_cfg:
        aid = cfg["id"]
        # 美股 ETF 跌深反彈組合走日線 ETF 引擎
        if cfg.get("kind") == "etf_portfolio":
            try:
                entry = run_etf_portfolio_account(cfg, state, errors, etf_cache)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{aid}: {e}")
                print(f"[{aid}] 處理失敗: {e}")
                continue
            if entry is not None:
                summary_accounts.append(entry)
            continue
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

# -*- coding: utf-8 -*-
"""美股 ETF 日線資料抓取（使用 yfinance 公開資料，不需要任何金鑰）。
採 auto_adjust=True（還原除權息與拆股），與 ag_bt71 回測資料完全一致。
內建美東收盤時間防呆：絕不把盤中尚未收盤的 K 線當成已收盤日線處理。
抓不到資料時回傳跳過清單，不中斷整體流程。"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")


def latest_closed_us_date(now_utc=None):
    """回傳目前「最晚可能已收盤」的美股交易日期（YYYY-MM-DD）。
    美股常規盤 16:00 ET 收盤，保留 15 分鐘緩衝（16:15 ET 後才算當天已收盤）。
    週末自動退回週五；國定假日則由 yfinance 實際回傳日期自然跳過。"""
    now_utc = now_utc or datetime.now(timezone.utc)
    now_ny = now_utc.astimezone(NY_TZ)
    d = now_ny.date()
    wd = d.weekday()  # 0=Mon .. 4=Fri, 5=Sat, 6=Sun
    if wd == 5:  # Saturday -> Friday
        return (d - timedelta(days=1)).isoformat()
    if wd == 6:  # Sunday -> Friday
        return (d - timedelta(days=2)).isoformat()
    # Weekday: before 16:15 ET -> previous weekday
    if (now_ny.hour, now_ny.minute) < (16, 15):
        back = 3 if wd == 0 else 1
        return (d - timedelta(days=back)).isoformat()
    return d.isoformat()


def _df_to_bars(df, max_date=None):
    """將 yfinance DataFrame 轉成乾淨的 bars list：[{date, open, high, low, close}]。"""
    if df is None or getattr(df, "empty", True):
        return []
    # 處理 yfinance 新版 MultiIndex 欄位
    cols = df.columns
    if hasattr(cols, "nlevels") and cols.nlevels > 1:
        df = df.droplevel(1, axis=1)
    needed = ("Open", "High", "Low", "Close")
    for col in needed:
        if col not in df.columns:
            return []
    df = df[list(needed)].dropna().sort_index()
    bars = []
    seen = set()
    for idx, row in df.iterrows():
        d_str = idx.strftime("%Y-%m-%d")
        if max_date and d_str > max_date:
            continue
        if d_str in seen:
            continue
        o, h, l, c = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])
        if o <= 0 or h <= 0 or l <= 0 or c <= 0 or h < l:
            continue
        seen.add(d_str)
        bars.append({"date": d_str, "open": o, "high": h, "low": l, "close": c})
    return bars


def fetch_etf_daily(tickers, period="2y", max_date=None):
    """用 yfinance 抓取多檔美股 ETF 還原日線（auto_adjust=True）。
    回傳 (data_map, skipped)，其中 data_map = {ticker: [bars...]}，
    skipped = [{"ticker": t, "reason": ...}]。
    抓不到或套件異常時不拋例外，留給呼叫端記錄並跳過當天。"""
    try:
        import yfinance as yf
    except Exception as e:  # noqa: BLE001
        return {}, [{"ticker": t, "reason": f"無法載入 yfinance: {e}"} for t in tickers]

    if max_date is None:
        max_date = latest_closed_us_date()

    data_map = {}
    skipped = []
    for ticker in tickers:
        try:
            df = yf.download(
                ticker,
                period=period,
                interval="1d",
                auto_adjust=True,
                progress=False,
                threads=False,
            )
            bars = _df_to_bars(df, max_date=max_date)
            if not bars:
                skipped.append({"ticker": ticker, "reason": "抓不到有效日線資料"})
                continue
            data_map[ticker] = bars
        except Exception as e:  # noqa: BLE001
            skipped.append({"ticker": ticker, "reason": str(e)[:120]})
    return data_map, skipped

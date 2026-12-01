# -*- coding: utf-8 -*-
"""技術指標：只用標準庫。約定：輸入 K 線 list（每根 dict，含 ts/open/high/low/close），
回傳與輸入等長的 list，不足的位子是 None，絕不偷看未來（只用當根及以前的資料）。"""
import math
from datetime import datetime, timezone


def closes(candles):
    return [float(c["close"]) for c in candles]


def ema_series(candles, period):
    """標準 EMA：前 period 根收盤價的 SMA 當種子，之後 EMA = close*k + prev*(1-k)，k=2/(n+1)。"""
    vals = closes(candles)
    out = [None] * len(vals)
    if len(vals) < period or period <= 0:
        return out
    k = 2.0 / (period + 1)
    seed = sum(vals[:period]) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, len(vals)):
        prev = vals[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def atr_series(candles, period):
    """Wilder 平滑 ATR：TR = max(high-low, |high-prev_close|, |low-prev_close|)。
    前 period 根 TR 的 SMA 當種子，之後 ATR = (prev*(n-1)+TR)/n。"""
    out = [None] * len(candles)
    if len(candles) < period + 1 or period <= 0:
        return out
    trs = [None] * len(candles)
    for i in range(1, len(candles)):
        h, l = float(candles[i]["high"]), float(candles[i]["low"])
        pc = float(candles[i - 1]["close"])
        trs[i] = max(h - l, abs(h - pc), abs(l - pc))
    # 需要 period 根 TR（index 1..period）當種子，種子落在 index=period
    seed = sum(trs[1:period + 1]) / period
    out[period] = seed
    prev = seed
    for i in range(period + 1, len(candles)):
        prev = (prev * (period - 1) + trs[i]) / period
        out[i] = prev
    return out


def bollinger_series(candles, period=20, mult=2.0):
    """布林通道：中軌=20 根 SMA，上/下軌 = SMA ± 2 × 母體標準差（pstdev，分母 N）。"""
    vals = closes(candles)
    mid = [None] * len(vals)
    up = [None] * len(vals)
    lo = [None] * len(vals)
    if len(vals) < period:
        return mid, up, lo
    for i in range(period - 1, len(vals)):
        w = vals[i - period + 1:i + 1]
        m = sum(w) / period
        var = sum((x - m) ** 2 for x in w) / period  # 母體變異數
        sd = math.sqrt(var)
        mid[i] = m
        up[i] = m + mult * sd
        lo[i] = m - mult * sd
    return mid, up, lo


def psar_series(candles, start=0.01, step=0.01, max_af=0.2):
    """拋物線 SAR（標準版）。回傳與 K 線等長的 SAR 值 list，前 2 根為 None。
    趨勢向上時 SAR 在價格下方、逐步上移；反轉時 SAR 跳到另一側。"""
    n = len(candles)
    out = [None] * n
    if n < 3:
        return out
    # 初始趨勢：用第 1 根與第 2 根收盤價判斷
    up = float(candles[1]["close"]) >= float(candles[0]["close"])
    af = start
    if up:
        sar = float(candles[0]["low"])
        ep = float(candles[1]["high"])
    else:
        sar = float(candles[0]["high"])
        ep = float(candles[1]["low"])
    out[1] = sar
    for i in range(2, n):
        prev_sar = sar
        h, l = float(candles[i]["high"]), float(candles[i]["low"])
        # SAR 先按 AF 移動，再用前兩根極值夾住（不能穿過前兩根的低/高點）
        sar = prev_sar + af * (ep - prev_sar)
        if up:
            sar = min(sar, float(candles[i - 1]["low"]), float(candles[i - 2]["low"]))
            if l < sar:  # 反轉向下
                up = False
                sar = ep
                ep = l
                af = start
                out[i] = sar
                continue
            if h > ep:
                ep = h
                af = min(af + step, max_af)
        else:
            sar = max(sar, float(candles[i - 1]["high"]), float(candles[i - 2]["high"]))
            if h > sar:  # 反轉向上
                up = True
                sar = ep
                ep = h
                af = start
                out[i] = sar
                continue
            if l < ep:
                ep = l
                af = min(af + step, max_af)
        out[i] = sar
    return out


def utc_day_key(ts_ms):
    """毫秒時間戳 → UTC 日期字串 YYYY-MM-DD（日線一律 UTC 日界，絕不用香港時間 1D）。"""
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def synthesize_daily_utc(candles):
    """用 1H（或任何）K 線合成 UTC 日 K：同一 UTC 日開=第一根開、高=最高、 低=最低、收=最後一根收。
    回傳依日期排序的 list，每筆含 date, open, high, low, close, ts（該日第一根 ts），
    以及 count（該日有幾根 K 線）。注意：暖機開頭那天常常只有幾根，是「不完整的 UTC 日」，
    拿來算價位會算錯，策略要用 complete_daily_utc() 只取完整的日子。"""
    days = {}
    order = []
    for c in candles:
        d = utc_day_key(int(c["ts"]))
        if d not in days:
            days[d] = {"date": d, "open": float(c["open"]), "high": float(c["high"]),
                       "low": float(c["low"]), "close": float(c["close"]), "ts": int(c["ts"]),
                       "count": 1}
            order.append(d)
        else:
            days[d]["high"] = max(days[d]["high"], float(c["high"]))
            days[d]["low"] = min(days[d]["low"], float(c["low"]))
            days[d]["close"] = float(c["close"])
            days[d]["count"] += 1
    return [days[d] for d in order]


def complete_daily_utc(candles, bars_per_day=24):
    """只回傳「完整」的 UTC 日 K（該日 K 線根數 = bars_per_day，1H 就是 24 根）。
    暖機開頭不完整的那天、以及還沒收完的今天，都不在裡面。"""
    return [d for d in synthesize_daily_utc(candles) if d["count"] == bars_per_day]


def synthesize_12h(candles_1h, offset_hours=0):
    """用 1H K 線合成 12H K 線，切 K 起點由 offset_hours 決定：
    0 → 00:00 / 12:00 UTC，4 → 04:00 / 16:00 UTC，8 → 08:00 / 20:00 UTC。
    每筆含 ts（該 12H 第一個 1H 的 ts）、open、high、low、close、
    quote_volume（12 根加總）、count。只有湊滿 12 根 1H 的才算「已收盤」，
    正在進行的半天不在裡面。"""
    buckets = {}
    order = []
    off = int(offset_hours) * 3600000
    for c in candles_1h:
        ts = int(c["ts"])
        key = (ts - off) // 43200000  # 切齊後的 12H 桶編號
        if key not in buckets:
            buckets[key] = {"ts": ts, "open": float(c["open"]),
                            "high": float(c["high"]), "low": float(c["low"]),
                            "close": float(c["close"]),
                            "quote_volume": float(c.get("quote_volume") or 0.0),
                            "count": 1}
            order.append(key)
        else:
            b = buckets[key]
            b["high"] = max(b["high"], float(c["high"]))
            b["low"] = min(b["low"], float(c["low"]))
            b["close"] = float(c["close"])
            b["quote_volume"] += float(c.get("quote_volume") or 0.0)
            b["count"] += 1
    return [buckets[k] for k in order if buckets[k]["count"] == 12]


def synthesize_12h_utc(candles_1h):
    """用 1H K 線合成 UTC 12H K 線（00:00–12:00、12:00–24:00 UTC）。
    為什麼不用 OKX 原生的 12H：OKX 的 12H 是按 UTC+8 對齊的（開盤在 UTC 04:00 / 16:00），
    跟規格「UTC 00:00 和 12:00 收盤」對不上（跟 1D 香港時間是同一個坑，專案一律用 UTC 日界）。
    每筆含 ts（該半天第一根 1H 的 ts）、open、high、low、close、quote_volume（12 根加總）、count。
    只有湊滿 12 根 1H 的半天才算「已收盤」，正在進行的半天不在裡面。"""
    return synthesize_12h(candles_1h, 0)

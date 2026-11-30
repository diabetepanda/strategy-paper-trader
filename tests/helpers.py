# -*- coding: utf-8 -*-
"""測試共用：造 K 線的小工具。ts 單位毫秒，預設從 2026-01-01 UTC 起，每根 1 小時。"""
import datetime

BASE_TS = int(datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def candle(ts, o, h, l, c):
    return {"ts": int(ts), "open": float(o), "high": float(h), "low": float(l),
            "close": float(c), "volume": 1.0, "confirm": "1"}


def series(closes, start_ts=BASE_TS, step_ms=3600000, opens=None):
    out = []
    for i, cl in enumerate(closes):
        o = opens[i] if opens else cl
        out.append(candle(start_ts + i * step_ms, o, max(o, cl) + 0.1, min(o, cl) - 0.1, cl))
    return out


def flat_then(flat_price, flat_n, rest_closes, step_ms=3600000):
    closes = [flat_price] * flat_n + list(rest_closes)
    return series(closes, step_ms=step_ms)

# -*- coding: utf-8 -*-
"""策略 4：R-Breaker B 版（1H，可隔日持有）"""
from indicators import atr_series, synthesize_daily_utc, complete_daily_utc, utc_day_key

STRATEGY_ID = "rbreaker"
STRATEGY_NAME = "R-Breaker B 版"
RULES_ZH = (
    "每天早上 UTC 00:00 用前一個 UTC 日的最高價 H、最低價 L、收盤價 C 換新價位："
    "P 是三者平均，R3、R2、R1 在上，S1、S2、S3 在下。\n"
    "空手時，1 小時收盤站上 R3 就做多，跌破 S3 就做空。\n"
    "做多時，如果今天已經收盤的 1 小時 K 最高價曾經超過 R2，之後收盤跌破 R1，"
    "就平掉多單、直接翻空；做空對稱：今天最低價曾經低於 S2，之後收盤站上 S1，就平空翻多。\n"
    "緊急止損在進場價上下 2.5 倍 ATR14（1H）。可以隔日持有，跨日就改用新一天的價位。沒有固定止盈。"
)

def _levels(candles):
    days = synthesize_daily_utc(candles)
    if len(days) < 2:
        return None
    # 前一個 UTC 日必須是「完整」的（1H 共 24 根）：暖機開頭不完整的那天要丟掉
    today_date = days[-1]["date"]
    complete = [d for d in complete_daily_utc(candles, bars_per_day=24) if d["date"] != today_date]
    if not complete:
        return None
    prev = complete[-1]  # 最近一個完整 UTC 日（今天還沒收完，不能用今天）
    # 若最後一根 K 線剛好是 UTC 00:00 的第一根，今天只有 1 根，days[-2] 仍是昨天，正確。
    h, l, c = prev["high"], prev["low"], prev["close"]
    p = (h + l + c) / 3.0
    return {
        "P": p,
        "R3": h + 2 * p - 2 * l,
        "R2": p + (h - l),
        "R1": 2 * p - l,
        "S1": 2 * p - h,
        "S2": p - (h - l),
        "S3": l - 2 * (h - p),
        "date": prev["date"],
    }

def _today_high_low(candles):
    """今天（UTC 日）已收盤 1H K 的最高價 / 最低價，含當根。"""
    today = utc_day_key(int(candles[-1]["ts"]))
    highs, lows = [], []
    for c in reversed(candles):
        if utc_day_key(int(c["ts"])) != today:
            break
        highs.append(float(c["high"]))
        lows.append(float(c["low"]))
    return max(highs), min(lows)

def evaluate(candles, position, ctx, params):
    atr_p = int(params.get("atr_period", 14))
    st_mult = float(params.get("stop_mult", 2.5))
    if len(candles) < 3:
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "暖機不足"}
    lv = _levels(candles)
    atr = atr_series(candles, atr_p)
    i = len(candles) - 1
    if lv is None or atr[i] is None:
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "暖機不足（需要前一個完整 UTC 日）"}
    c = float(candles[i]["close"])
    dist = st_mult * atr[i]
    direction = position["direction"] if position else None
    if direction is None:
        if c > lv["R3"]:
            return {"action": "long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤站上 R3"}
        if c < lv["S3"]:
            return {"action": "short", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤跌破 S3"}
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "無訊號"}
    day_high, day_low = _today_high_low(candles)
    if direction == "long":
        if day_high > lv["R2"] and c < lv["R1"]:
            return {"action": "flip_short", "stop_distance": dist, "stop_mode": "intrabar", "reason": "今天最高曾超過 R2，收盤跌破 R1，平多翻空"}
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "續抱多單"}
    if day_low < lv["S2"] and c > lv["S1"]:
        return {"action": "flip_long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "今天最低曾低於 S2，收盤站上 S1，平空翻多"}
    return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "續抱空單"}

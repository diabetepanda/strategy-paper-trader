# -*- coding: utf-8 -*-
"""策略 5：拋物線 SAR + EMA200（4H，不限持有）"""
from indicators import psar_series, ema_series, atr_series

STRATEGY_ID = "psar_ema"
STRATEGY_NAME = "拋物線 SAR + EMA200"
RULES_ZH = (
    "拋物線 SAR 參數：起始 0.01、每次加 0.01、上限 0.2。SAR 在價格下方代表漲勢，在上方代表跌勢。\n"
    "收盤價由下往上穿過 SAR（SAR 翻到價格下方），而且收盤價在 EMA200 之上，就做多；"
    "空單對稱：收盤由上往下穿過 SAR，而且收盤價在 EMA200 之下，就做空。\n"
    "收盤價站到 SAR 另一側就平倉；如果同一根同時符合反向進場條件，就直接反手。\n"
    "緊急止損在進場價上下 3 倍 ATR14。沒有固定止盈，"
    "價格漲到賺 1R 之後，止損會移到保本再加 0.14%。"
)

def evaluate(candles, position, ctx, params):
    ema_p = int(params.get("ema_period", 200))
    atr_p = int(params.get("atr_period", 14))
    st_mult = float(params.get("stop_mult", 3.0))
    if len(candles) < ema_p + 2:
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "暖機不足（需要 EMA200）"}
    sar = psar_series(candles, float(params.get("psar_start", 0.01)),
                      float(params.get("psar_step", 0.01)), float(params.get("psar_max", 0.2)))
    ema = ema_series(candles, ema_p)
    atr = atr_series(candles, atr_p)
    i = len(candles) - 1
    if sar[i] is None or sar[i-1] is None or ema[i] is None or atr[i] is None:
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "暖機不足"}
    c, c_prev = float(candles[i]["close"]), float(candles[i-1]["close"])
    dist = st_mult * atr[i]
    direction = position["direction"] if position else None
    cross_up = c_prev <= sar[i-1] and c > sar[i]  # 由下往上穿 SAR（SAR 翻到下方）
    cross_dn = c_prev >= sar[i-1] and c < sar[i]
    if direction is None:
        if cross_up and c > ema[i]:
            return {"action": "long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤由下往上穿過 SAR，且在 EMA200 之上"}
        if cross_dn and c < ema[i]:
            return {"action": "short", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤由上往下穿過 SAR，且在 EMA200 之下"}
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "無訊號"}
    if direction == "long":
        if cross_dn and c < ema[i]:
            return {"action": "flip_short", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤穿到 SAR 下方且在 EMA200 之下，反手做空"}
        if c < sar[i]:
            return {"action": "exit", "stop_distance": None, "stop_mode": "intrabar", "reason": "收盤站到 SAR 另一側"}
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "續抱多單"}
    if cross_up and c > ema[i]:
        return {"action": "flip_long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤穿到 SAR 上方且在 EMA200 之上，反手做多"}
    if c > sar[i]:
        return {"action": "exit", "stop_distance": None, "stop_mode": "intrabar", "reason": "收盤站到 SAR 另一側"}
    return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "續抱空單"}

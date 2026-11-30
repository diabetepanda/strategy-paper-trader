# -*- coding: utf-8 -*-
"""策略 3：布林回歸 + EMA200（4H，不限持有）"""
from indicators import bollinger_series, ema_series, atr_series

STRATEGY_ID = "bollinger_ema"
STRATEGY_NAME = "布林回歸 + EMA200"
RULES_ZH = (
    "布林通道是 20 根平均線上下加減 2 倍母體標準差。\n"
    "前一根收盤在下軌下方、這一根收盤回到下軌之上，而且收盤價在 EMA200 之上，就做多；"
    "空單對稱：前一根在上軌上方、這一根跌回上軌之下，而且收盤價在 EMA200 之下，就做空。\n"
    "做多之後收盤回到中軌（大於等於中軌）就出場，做空之後收盤回到中軌（小於等於中軌）就出場。\n"
    "止損是 2 倍 ATR14，但「以收盤價判斷」：收盤價破了止損，才在下一根開盤平倉，盤中碰到不算。"
    "賺到 1R 之後移到保本加 0.14%，一樣用收盤價判斷。\n"
    "被止損打掉之後，要等下一次新的「穿回」才能再進場，不會馬上追回去。"
)

def evaluate(candles, position, ctx, params):
    bb_p = int(params.get("bb_period", 20))
    bb_m = float(params.get("bb_mult", 2.0))
    ema_p = int(params.get("ema_period", 200))
    atr_p = int(params.get("atr_period", 14))
    st_mult = float(params.get("stop_mult", 2.0))
    if len(candles) < ema_p + 2:
        return {"action": None, "stop_distance": None, "stop_mode": "close", "reason": "暖機不足（需要 EMA200）"}
    mid, up, lo = bollinger_series(candles, bb_p, bb_m)
    ema = ema_series(candles, ema_p)
    atr = atr_series(candles, atr_p)
    i = len(candles) - 1
    if mid[i] is None or mid[i-1] is None or ema[i] is None or atr[i] is None:
        return {"action": None, "stop_distance": None, "stop_mode": "close", "reason": "暖機不足"}
    c, c_prev = float(candles[i]["close"]), float(candles[i-1]["close"])
    dist = st_mult * atr[i]
    direction = position["direction"] if position else None
    # 穿回訊號：前一根在軌外、這一根回到軌內
    cross_up = c_prev < lo[i-1] and c > lo[i]
    cross_dn = c_prev > up[i-1] and c < up[i]
    if direction is None:
        if cross_up and c > ema[i]:
            return {"action": "long", "stop_distance": dist, "stop_mode": "close", "reason": "收盤由下軌下方穿回下軌之上，且在 EMA200 之上"}
        if cross_dn and c < ema[i]:
            return {"action": "short", "stop_distance": dist, "stop_mode": "close", "reason": "收盤由上軌上方跌回上軌之下，且在 EMA200 之下"}
        return {"action": None, "stop_distance": None, "stop_mode": "close", "reason": "無訊號"}
    if direction == "long":
        if c >= mid[i]:
            return {"action": "exit", "stop_distance": None, "stop_mode": "close", "reason": "收盤回到中軌"}
        return {"action": None, "stop_distance": None, "stop_mode": "close", "reason": "續抱多單"}
    if c <= mid[i]:
        return {"action": "exit", "stop_distance": None, "stop_mode": "close", "reason": "收盤回到中軌"}
    return {"action": None, "stop_distance": None, "stop_mode": "close", "reason": "續抱空單"}

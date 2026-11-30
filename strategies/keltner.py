# -*- coding: utf-8 -*-
"""策略 1：肯特納通道突破（4H，不限持有）"""
from indicators import ema_series, atr_series

STRATEGY_ID = "keltner"
STRATEGY_NAME = "肯特納通道突破"
RULES_ZH = (
    "中軌是 20 根 EMA，上下軌是中軌加減 2.5 倍 ATR20。\n"
    "收盤價由下往上穿過上軌就做多，由上往下穿過下軌就做空。\n"
    "做多之後，收盤價跌回中軌下方就平倉；做空之後，收盤價回到中軌上方就平倉。\n"
    "出現反向進場訊號就直接反手（先平舊倉、再開新倉）。\n"
    "初始止損在進場價上下 2.5 倍 ATR14 的地方，沒有固定止盈，"
    "價格漲到賺 1R 之後，止損會移到保本再加 0.14%。"
)

def evaluate(candles, position, ctx, params):
    ema_p = int(params.get("ema_period", 20))
    atr_p = int(params.get("atr_period", 20))
    atr_s = int(params.get("atr_stop_period", 14))
    ch_mult = float(params.get("channel_mult", 2.5))
    st_mult = float(params.get("stop_mult", 2.5))
    if len(candles) < max(ema_p, atr_p, atr_s) + 2:
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "暖機不足"}
    ema = ema_series(candles, ema_p)
    atr = atr_series(candles, atr_p)
    atr_stop = atr_series(candles, atr_s)
    i = len(candles) - 1
    if ema[i] is None or ema[i-1] is None or atr[i] is None or atr[i-1] is None or atr_stop[i] is None:
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "暖機不足"}
    up, up_prev = ema[i] + ch_mult * atr[i], ema[i-1] + ch_mult * atr[i-1]
    lo, lo_prev = ema[i] - ch_mult * atr[i], ema[i-1] - ch_mult * atr[i-1]
    mid = ema[i]
    c, c_prev = float(candles[i]["close"]), float(candles[i-1]["close"])
    dist = st_mult * atr_stop[i]
    direction = position["direction"] if position else None
    # 進場：收盤穿越上下軌（前一根在軌內側、這一根在軌外側）
    cross_up = c_prev <= up_prev and c > up
    cross_dn = c_prev >= lo_prev and c < lo
    if direction is None:
        if cross_up:
            return {"action": "long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤突破上軌"}
        if cross_dn:
            return {"action": "short", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤跌破下軌"}
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "無訊號"}
    if direction == "long":
        if cross_dn:
            return {"action": "flip_short", "stop_distance": dist, "stop_mode": "intrabar", "reason": "反向跌破下軌，反手做空"}
        if c < mid:
            return {"action": "exit", "stop_distance": None, "stop_mode": "intrabar", "reason": "收盤跌回中軌下方"}
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "續抱多單"}
    # short
    if cross_up:
        return {"action": "flip_long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "反向突破上軌，反手做多"}
    if c > mid:
        return {"action": "exit", "stop_distance": None, "stop_mode": "intrabar", "reason": "收盤回到中軌上方"}
    return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "續抱空單"}

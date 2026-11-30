# -*- coding: utf-8 -*-
"""策略 2：Dual Thrust A 版（1H，永遠在場）"""
from indicators import atr_series, synthesize_daily_utc, complete_daily_utc

STRATEGY_ID = "dual_thrust"
STRATEGY_NAME = "Dual Thrust A 版"
RULES_ZH = (
    "每天早上 UTC 00:00 換新價位。用前 4 個已收盤的 UTC 日 K 算："
    "最高價的最高是 HH、最低價的最低是 LL、收盤價的最高是 HC、收盤價的最低是 LC，"
    "Range 取 HH 減 LC、HC 減 LL 兩者較大的一個。\n"
    "上軌是今天 UTC 開盤價加 0.5 倍 Range，下軌是開盤價減 0.5 倍 Range。\n"
    "1 小時收盤站上上軌就做多，跌破下軌就做空，持倉中出現反向訊號就直接反手，永遠在場。\n"
    "緊急止損在進場價上下 2.5 倍 ATR14（1H）。被止損打掉的那一根不反手，"
    "等下一個收盤訊號再進場。沒有固定止盈。"
)

def _levels(candles, params):
    """回傳 (上軌, 下軌)；資料不足回傳 (None, None)。
    用前 4 根已收盤 UTC 日 K（不含今天）+ 今天 UTC 開盤價。"""
    days = synthesize_daily_utc(candles)
    if len(days) < 5:
        return None, None
    today = days[-1]
    # 前 4 天必須是「完整」的 UTC 日（1H 共 24 根）：暖機開頭不完整的那天要丟掉，不能拿來算
    prev4 = complete_daily_utc(candles, bars_per_day=24)
    prev4 = [d for d in prev4 if d["date"] != today["date"]][-4:]
    if len(prev4) < 4:
        return None, None
    # 若今天還只有 1 根 1H，days[-1] 仍是今天；若 candles 剛好跨日需確認今天有開盤價即可
    hh = max(d["high"] for d in prev4)
    ll = min(d["low"] for d in prev4)
    hc = max(d["close"] for d in prev4)
    lc = min(d["close"] for d in prev4)
    rng = max(hh - lc, hc - ll)
    k = float(params.get("k1", 0.5))
    k2 = float(params.get("k2", 0.5))
    return today["open"] + k * rng, today["open"] - k2 * rng

def evaluate(candles, position, ctx, params):
    atr_p = int(params.get("atr_period", 14))
    st_mult = float(params.get("stop_mult", 2.5))
    if len(candles) < 2:
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "暖機不足"}
    up, lo = _levels(candles, params)
    atr = atr_series(candles, atr_p)
    i = len(candles) - 1
    if up is None or atr[i] is None:
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "暖機不足（需要 4 個完整 UTC 日）"}
    c = float(candles[i]["close"])
    dist = st_mult * atr[i]
    direction = position["direction"] if position else None
    if c > up:
        if direction == "long":
            return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "續抱多單"}
        if direction == "short":
            return {"action": "flip_long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤站上上軌，反手做多"}
        return {"action": "long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤站上上軌"}
    if c < lo:
        if direction == "short":
            return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "續抱空單"}
        if direction == "long":
            return {"action": "flip_short", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤跌破下軌，反手做空"}
        return {"action": "short", "stop_distance": dist, "stop_mode": "intrabar", "reason": "收盤跌破下軌"}
    return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": "在上下軌之間，無訊號"}

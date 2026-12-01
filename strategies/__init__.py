# -*- coding: utf-8 -*-
"""策略外掛：每個檔案一個策略，統一介面 evaluate(candles, position, ctx, params)。
回傳 dict：{"action": None|"long"|"short"|"exit"|"flip_long"|"flip_short",
"stop_distance": float|None, "stop_mode": "intrabar"|"close", "reason": str}
- candles：已收盤 K 線（只到當根收盤為止，絕不含未來）。
- position：None 或 {"direction": "long"/"short"}。
- ctx：每帳戶持久 dict，策略可用來記狀態（例如當天最高價）。
- stop_distance：進場價到初始止損的距離（價格單位），引擎用「進場價 ∓ 距離」算止損價。
"""
import importlib

REGISTRY = {
    "keltner": "strategies.keltner",
    "dual_thrust": "strategies.dual_thrust",
    "bollinger_ema": "strategies.bollinger_ema",
    "rbreaker": "strategies.rbreaker",
    "psar_ema": "strategies.psar_ema",
    "g1l_keltner": "strategies.g1l_keltner",
    "v2x_ens": "strategies.v2x_ens",
    "etf_dip": "strategies.etf_dip",
}


def load_strategy(strategy_id):
    mod = importlib.import_module(REGISTRY[strategy_id])
    return mod

# -*- coding: utf-8 -*-
"""策略 V2X / V2XTP：12H Keltner 分散切 K＋時間停損（一個帳戶同時持有多個幣，共用同一份資金）。
兩個帳戶規則完全相同，只差在 V2XTP 多一條「半倉停利」：用 params["partial_tp_r"]
區分（V2X 是 None，V2XTP 是 5）。
白話規則：
- 幣池是 40 個 USDT 永續合約，每次要開新倉時，用「在這一刻之前已收盤的 1H K」
  算每個幣過去 30 天的成交額（USDT），只有前 30 名可以開新倉；已經持有的不會因為
  掉出前 30 名而被平倉。
- 三份子策略（分散切 K）：用 1H K 自己合成 12H K，切 K 起點有三種：00/12 UTC、
  04/16 UTC、08/20 UTC。每一種是一個獨立的子策略，指標各自計算；每個子策略在每個幣
  最多一個倉位，所以同一個幣最多會有三個子倉。
- 指標都用已收盤的 12H K 線（每個子策略自己的）：中軌 = 收盤價 EMA15，
  上軌 = 中軌 + 2.0 × ATR20，停損用的 ATR = ATR14（Wilder 算法）。
- 進場只做多：前一根收盤 ≤ 前一根上軌，而且這一根收盤 > 這一根上軌（穿越訊號），
  就在下一根 12H 開盤以市價買進。模擬成交價 = 下一根 12H 的開盤價，也就是那一小時
  1H K 的開盤價。
- 三個濾網都在訊號 K 收盤時判斷，只能用當下已收盤的資料：
  (a) BTC 最後一根已收盤的日 K（00:00 UTC 起算）收盤 > BTC 日 EMA150；
  (b) 該幣最後一次已結算的資金費率 ≤ 0.05%，抓不到就允許；
  (c) 山寨季：BTC、ETH 以外的幣，要求 ETH/BTC 日比值（ETH 日收盤 ÷ BTC 日收盤）
  > 這個比值自己的日 EMA50。BTC 和 ETH 不受這條限制。
- 停損與出場：初始停損 = 進場價 − 2.5 × ATR14（用訊號 K 的 ATR14），
  R = 進場價 − 初始停損。保本：最高價一碰到進場價 + 1R，從下一根 K 開始把停損移到
  進場價 × 1.0014。跌破出場：該子策略的 12H 收盤 < 中軌，下一根 12H 開盤以市價平倉。
  時間停損：從進場那一根 12H 開始算，連同進場那根共 10 根 12H 收盤內，如果沒有任何
  一根「收盤價」≥ 進場價 + 1R，就在第 10 根收盤後的下一根 12H 開盤以市價平倉。
  注意時間停損看收盤價，保本移停損看最高價，兩者不一樣；只要其中一根收盤曾經
  ≥ 進場價 + 1R，這筆就不再受時間停損限制。停損在 K 線內觸發，同一根先檢查停損。
  不做空、不反手。V2X 沒有停利。
- 只有 V2XTP：半倉停利。最高價第一次碰到進場價 + 5R 時，在 5R 這個價格平掉這個子倉
  的一半數量（模擬限價成交，一樣算手續費和滑價），每個子倉只會半倉停利一次；剩下的
  一半照上面所有出場規則繼續。同一根 K 如果同時碰到停損和 5R，先算停損。
- 部位與槓桿：每筆風險 = 當下含浮動盈虧的帳戶權益 × 0.5% ÷ 3，數量 = 風險 ÷
  （進場價 − 停損價）。開倉前：(所有現有倉位依最新價格的名目價值 + 新倉名目價值)
  ÷ 含浮動盈虧的權益，大於 1.5 就跳過這一筆，不縮小部位、不強制減倉。
  同時出現多個訊號時，依 30 天成交額由大到小處理。
- 成本：吃單手續費每邊 0.05%、滑價每邊 0.01%。持倉跨過資金費率結算時，依真實資金
  費率計入（費率為正時多單要付）。
這個檔案只放「算指標、排名、濾網、倉位大小」這些純函數（好測試、不用網路）；
多倉位的持倉管理在 portfolio.py。
"""
from indicators import ema_series
from strategies.g1l_keltner import (keltner_bands, stop_atr, btc_filter_ok,
                                    turnover_rank, position_qty, COINS,
                                    last_funding_rate)

STRATEGY_ID = "v2x_ens"
STRATEGY_NAME = "V2x-T 分散切K＋時間停損"
STRATEGY_NAME_TP = "V2x-T＋5R 半倉停利"

# 三種切法：標籤 → 1H 合成 12H 的 offset（小時）
SLICES = ["00", "04", "08"]
SLICE_OFFSETS = {"00": 0, "04": 4, "08": 8}
# 資金費率濾網上限：最後一次已結算的費率 ≤ 0.05% 才可以開新倉
FUNDING_LIMIT = 0.0005
# 山寨季濾網：ETH/BTC 日比值的 EMA 期間
ALTSEASON_EMA = 50

RULES_ZH = (
    "一個帳戶同時持有多個幣，共用同一份資金，各自從 10,000 USDT 起跑；V2X 和 V2XTP 是兩個\n"
    "獨立帳戶，資金和持倉完全分開。\n"
    "幣池是 40 個 USDT 永續合約，每次要開新倉時，用之前已收盤的 1H K 算每個幣過去 30 天的成交額\n"
    "（USDT），只有前 30 名可以開新倉；已經持有的不會因為掉出前 30 名而被平倉。\n"
    "三份子策略（分散切 K）：用 1H K 自己合成 12H K，切法有三種：00/12、04/16、08/20 UTC。\n"
    "每一種是獨立的子策略、指標各自算，每個子策略在每個幣最多一個倉位，所以同一個幣最多有三個子倉。\n"
    "指標都用已收盤的 12H K 線：中軌是收盤價 EMA15，上軌是中軌加 2.0 倍 ATR20，停損用 ATR14。\n"
    "進場只做多：前一根收盤在上軌之下、這一根收盤站上上軌（穿越），就在下一根 12H 開盤買進。\n"
    "三個濾網都在訊號收盤時判斷，只用當下已收盤的資料：(a) BTC 日線收盤要在日線 EMA150 之上；\n"
    "(b) 該幣最後一次已結算的資金費率不超過 0.05%，抓不到就允許；(c) 山寨季：BTC、ETH 以外的幣，\n"
    "要求 ETH/BTC 日比值高於比值自己的日 EMA50，BTC 和 ETH 不受這條限制。\n"
    "出場：初始停損在進場價下方 2.5 倍 ATR14，K 線內碰到就出場，開盤跳空穿過用開盤價成交；\n"
    "最高價碰到進場價加 1R 後，從下一根起把停損移到進場價加 0.14%；12H 收盤跌破中軌時，\n"
    "下一根開盤出場；同一根 K 線內停損優先。\n"
    "時間停損：從進場那根起算，連同進場那根共 10 根 12H 收盤內，如果沒有任何一根收盤價達到\n"
    "進場價加 1R，就在第 10 根收盤後的下一根開盤平倉；只要有一根收盤到過 1R，就不再受時間停損限制。\n"
    "注意：時間停損看收盤價，保本移停損看最高價，兩者不一樣。\n"
    "部位：每筆風險是當下含浮動盈虧的權益乘 0.5% 再除以 3，數量是風險除以停損距離；\n"
    "開倉前總名目除以含浮動盈虧的權益超過 1.5 倍就整筆跳過，不縮小部位；多個訊號同時出現時，\n"
    "依 30 天成交額由大到小處理。成本：手續費每邊 0.05%、滑價每邊 0.01%、資金費照實際費率。"
)

RULES_ZH_TP_EXTRA = (
    "\nV2XTP 比 V2X 多一條「半倉停利」：最高價第一次碰到進場價加 5R 時，在 5R 這個價格平掉\n"
    "這個子倉的一半數量（模擬限價成交，一樣算手續費和滑價），每個子倉只會半倉停利一次；\n"
    "剩下的一半照上面所有出場規則繼續。同一根 K 如果同時碰到停損和 5R，先算停損。\n"
    "其他規則（進場、濾網、停損、時間停損、部位大小、槓桿上限）兩個帳戶完全相同。"
)


def strategy_name(params):
    """兩個帳戶共用這個策略檔，名字按 partial_tp_r 區分。"""
    if params.get("partial_tp_r") is not None:
        return STRATEGY_NAME_TP
    return STRATEGY_NAME


def rules_zh(params):
    """規則說明：V2XTP 在基本規則後面多一段半倉停利的說明。"""
    if params.get("partial_tp_r") is not None:
        return RULES_ZH + RULES_ZH_TP_EXTRA
    return RULES_ZH


DEFAULT_PARAMS = {
    "ema_period": 15, "atr_period": 20, "atr_stop_period": 14,
    "channel_mult": 2.0, "stop_mult": 2.5,
    "risk_pct": 0.005, "risk_divisor": 3, "risk_base": "total_equity",
    "max_leverage": 1.5,
    "universe_top_n": 30, "turnover_days": 30,
    "partial_tp_r": None, "time_stop_bars": 10,
    "slices": "00,04,08",
}


def entry_signal(candles, mid, upper, atr_stop, params):
    """穿越訊號：前一根收盤 ≤ 前一根上軌，而且這一根收盤 > 這一根上軌才成立。
    回傳 (是否成立, 止損距離, 原因)。前一根的上軌用前一根以前的 K 線算，絕不偷看未來。"""
    if mid is None or upper is None or atr_stop is None or len(candles) < 2:
        return False, None, ""
    prev_mid, prev_upper = keltner_bands(candles[:-1], int(params.get("ema_period", 15)),
                                         int(params.get("atr_period", 20)),
                                         float(params.get("channel_mult", 2.0)))
    if prev_upper is None:
        return False, None, ""
    prev_close = float(candles[-2]["close"])
    close = float(candles[-1]["close"])
    if prev_close <= prev_upper and close > upper:
        return True, float(params.get("stop_mult", 2.5)) * atr_stop, "穿越上軌"
    return False, None, ""


def funding_ok(funding_map, bar_close_ts, limit=FUNDING_LIMIT):
    """資金費率濾網：該幣最後一次已結算的費率 ≤ 0.05% 才通過；抓不到費率就允許。"""
    rate = last_funding_rate(funding_map, bar_close_ts)
    if rate is None:
        return True
    return rate <= limit


def altseason_ok(eth_daily_candles, btc_daily_candles, ema_period=ALTSEASON_EMA):
    """山寨季濾網：ETH/BTC 日比值（ETH 日收盤 ÷ BTC 日收盤）> 比值自己的日 EMA50 才開。
    兩個日線序列按 ts 對齊，只用已收盤的日線；資料不足 51 根時濾網關（不開新倉）。"""
    btc_by_ts = {int(c["ts"]): float(c["close"]) for c in btc_daily_candles}
    ratios = []
    for c in eth_daily_candles:
        b = btc_by_ts.get(int(c["ts"]))
        if b and b > 0:
            ratios.append({"ts": int(c["ts"]), "close": float(c["close"]) / b})
    if len(ratios) < ema_period + 1:
        return False
    ema = ema_series(ratios, ema_period)
    i = len(ratios) - 1
    if ema[i] is None:
        return False
    return ratios[i]["close"] > ema[i]


def entry_filters_ok(coin, ctx):
    """進場濾網（三個都要過）：(a) 大盤濾網 (b) 資金費率 (c) 山寨季（BTC、ETH 不受限制）。
    ctx 裡的日線和資金費率都只到訊號 K 收盤為止，絕不含未來。"""
    if not ctx.get("filter_on"):
        return False
    if not funding_ok(ctx.get("funding_map") or {}, ctx["bar_close_ts"]):
        return False
    if coin not in ("BTC", "ETH"):
        if not altseason_ok(ctx.get("eth_daily") or [], ctx.get("btc_daily") or []):
            return False
    return True


def trade_exit_reason(order):
    """訊號出場的交易紀錄原因：V2X 直接寫 pending 單上的原因（跌破中軌／時間停損）。"""
    return order.get("reason") or "訊號出場"


def mid_break_reason():
    """收盤跌破中軌時，pending 出場單的 reason。"""
    return "跌破中軌"

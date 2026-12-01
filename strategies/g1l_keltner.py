# -*- coding: utf-8 -*-
"""策略 G1L：12H Keltner 多頭組合（一個帳戶同時持有多個幣，共用同一份資金）。
白話規則：
- 幣池是 40 個 USDT 永續合約，每根 12H K 線收盤時，用每個幣「過去 30 天的成交額
  （USDT）」排名，只有當下前 30 名的幣可以開新倉；已經持有的不會因為掉出前 30 名而被平倉。
- 指標都用已收盤的 12H K 線：中軌 = 收盤價 EMA15，上軌 = 中軌 + 2.5 × ATR20，
  停損用的 ATR = ATR14。
- 大盤濾網：BTC 最後一根已收盤的日線（UTC）收盤價 > 日線 EMA150，濾網才開。
- 進場只做多：某幣 12H 收盤 > 上軌，而且濾網開，而且該幣目前沒有持倉，就在下一根
  12H 開盤價做多。倉位大小讓「進場價到初始停損的距離」剛好等於帳戶已實現權益的 0.5%。
- 總槓桿上限 1.5 倍：開這筆之後，所有持倉總名目價值除以總權益（已實現權益 + 以開盤價計的
  浮動損益，跟網站顯示同一套）會超過 1.5 倍，這筆就整筆略過，不縮小下單；倉位大小仍只用
  已實現權益的 0.5% 算。同一根 K 線多個幣同時出訊號，按過去 30 天成交額由大到小處理。
- 出場：初始停損 = 進場價 − 2.5 × ATR14，K 線內碰到就出場，開盤跳空穿過用開盤價成交；
  浮盈達 +1R 後，從下一根 12H 起把停損移到進場價 +0.14%；12H 收盤 < 中軌時，下一根
  開盤出場；同一根 K 線內止損優先。
- 成本跟其他帳戶一樣：手續費每邊 0.05%、滑價 1bp、資金費照 OKX 公開實際費率。
這個檔案只放「算指標、排名、濾網、倉位大小」這些純函數（好測試、不用網路）；
多倉位的持倉管理在 portfolio.py。
"""
from indicators import ema_series, atr_series

STRATEGY_ID = "g1l_keltner"
STRATEGY_NAME = "G1L 12H Keltner 多頭組合"
RULES_ZH = (
    "一個帳戶同時持有多個幣，共用同一份資金，各自從 10,000 USDT 起跑。\n"
    "幣池是 40 個 USDT 永續合約，每根 12H K 線收盤時，用過去 30 天的成交額（USDT）排名，"
    "只有當下前 30 名的幣可以開新倉；已經持有的不會因為掉出前 30 名而被平倉。\n"
    "中軌是收盤價的 EMA15，上軌是中軌加 2.5 倍 ATR20，停損用 ATR14。\n"
    "大盤濾網：BTC 最後一根已收盤的日線收盤價要在日線 EMA150 之上，濾網才開。\n"
    "進場只做多：某幣 12H 收盤高於上軌、濾網開、目前沒持倉，就在下一根 12H 開盤價做多；"
    "倉位大小讓進場價到初始停損的距離剛好等於已實現權益的 0.5%。\n"
    "總槓桿上限 1.5 倍：開這筆之後總名目價值除以總權益（已實現權益加浮動損益）會超過 1.5 倍，"
    "這筆整筆略過，不縮小下單；倉位大小仍只用已實現權益的 0.5% 算。\n"
    "同一根 K 線多個幣同時出訊號，按過去 30 天成交額由大到小處理。\n"
    "出場：初始停損在進場價下方 2.5 倍 ATR14，K 線內碰到就出場，開盤跳空穿過用開盤價成交；"
    "浮盈達 +1R 後，從下一根 12H 起把停損移到進場價加 0.14%；"
    "12H 收盤跌破中軌時，下一根開盤出場；同一根 K 線內止損優先。"
)

# 候選幣池：40 個 USDT 永續合約（OKX 上沒有或抓不到的，執行時跳過並在網站註明）
COINS = ["BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LINK", "LTC",
         "TRX", "DOT", "BCH", "ATOM", "NEAR", "FIL", "ETC", "UNI", "APT", "OP",
         "XLM", "HBAR", "AAVE", "CRV", "SAND", "MANA", "AXS", "ALGO", "KSM", "PEOPLE",
         "SHIB", "ICP", "BICO", "CFX", "BAT", "DYDX", "TRB", "GALA", "IOST", "CHZ"]

DEFAULT_PARAMS = {
    "ema_period": 15, "atr_period": 20, "atr_stop_period": 14,
    "channel_mult": 2.5, "stop_mult": 2.5,
    "risk_pct": 0.005, "max_leverage": 1.5,
    "universe_top_n": 30, "turnover_days": 30,
}


def keltner_bands(candles, ema_period=15, atr_period=20, mult=2.5):
    """回傳 (中軌, 上軌) 在最後一根已收盤 K 線的值；暖機不足回傳 (None, None)。
    只用當根及以前的 K 線，絕不偷看未來。停損用的 ATR14 另外用 stop_atr() 算。"""
    if len(candles) < max(ema_period, atr_period) + 2:
        return None, None
    ema = ema_series(candles, ema_period)
    atr = atr_series(candles, atr_period)
    i = len(candles) - 1
    if ema[i] is None or atr[i] is None:
        return None, None
    mid = ema[i]
    return mid, mid + mult * atr[i]


def stop_atr(candles, atr_stop_period=14):
    """停損用的 ATR14 在最後一根的值；暖機不足回傳 None。"""
    if len(candles) < atr_stop_period + 2:
        return None
    atr = atr_series(candles, atr_stop_period)
    return atr[len(candles) - 1]


def btc_filter_ok(daily_candles, ema_period=150):
    """大盤濾網：最後一根已收盤日線的收盤價 > 日線 EMA150 才開。
    日線不足 151 根（暖機不足）時濾網關，絕不開新倉。"""
    if len(daily_candles) < ema_period + 1:
        return False
    ema = ema_series(daily_candles, ema_period)
    i = len(daily_candles) - 1
    if ema[i] is None:
        return False
    return float(daily_candles[i]["close"]) > ema[i]


def turnover_30d(candles, turnover_days=30, bars_per_day=2):
    """過去 N 天的成交額（USDT）：最近 N×2 根 12H K 線的 quote_volume 總和。
    K 線不夠時就用現有的全部加總（暖機開頭才會發生）。"""
    n = turnover_days * bars_per_day
    window = candles[-n:] if len(candles) >= n else list(candles)
    return sum(float(c.get("quote_volume") or 0.0) for c in window)


def turnover_rank(candles_by_coin, turnover_days=30, top_n=30):
    """回傳 (前 N 名的幣 list（成交額由大到小）, {幣: 成交額}）。
    只有有 K 線資料的幣才參與排名。"""
    turnovers = {}
    for coin, candles in candles_by_coin.items():
        if candles:
            turnovers[coin] = turnover_30d(candles, turnover_days)
    ranked = sorted(turnovers.items(), key=lambda kv: kv[1], reverse=True)
    return [coin for coin, _ in ranked[:top_n]], turnovers


def position_qty(realized_equity, stop_distance, risk_pct=0.005):
    """倉位數量：風險 = 已實現權益 × risk_pct，數量 = 風險 ÷ 止損距離。
    止損距離 <=0 或權益 <=0 回傳 0。"""
    if realized_equity <= 0 or stop_distance <= 0:
        return 0.0
    return (realized_equity * risk_pct) / stop_distance


def last_funding_rate(funding_map, before_ts):
    """在 before_ts 之前「最後一次已結算」的資金費率；沒有結算紀錄回傳 None。
    只用已結算的費率，絕不偷看未來。"""
    settled = [(ts, r) for ts, r in (funding_map or {}).items() if ts < before_ts]
    if not settled:
        return None
    return max(settled, key=lambda kv: kv[0])[1]


# ---- 引擎用的策略鉤子（portfolio.py 透過這些函數問策略，G1L 與 V2X 共用同一套引擎）----
def entry_signal(candles, mid, upper, atr_stop, params):
    """進場訊號：這根收盤 > 上軌就成立。回傳 (是否成立, 止損距離, 原因)。
    G1L 只看這一根收盤有沒有站上上軌。"""
    if mid is None or upper is None or atr_stop is None:
        return False, None, ""
    c = float(candles[-1]["close"])
    if c > upper:
        return True, float(params.get("stop_mult", 2.5)) * atr_stop, "收盤突破上軌"
    return False, None, ""


def entry_filters_ok(coin, ctx):
    """進場濾網：G1L 只有大盤濾網（BTC 日線收盤 > EMA150），ctx["filter_on"] 已經算好。"""
    return bool(ctx.get("filter_on"))


def trade_exit_reason(order):
    """訊號出場的交易紀錄原因：G1L 沿用舊寫法，一律寫「訊號出場」。
    （pending 單上的 reason 是「收盤跌破中軌」，交易紀錄寫「訊號出場」是歷史寫法，保留不改。）"""
    return "訊號出場"


def mid_break_reason():
    """收盤跌破中軌時，pending 出場單的 reason。"""
    return "收盤跌破中軌"

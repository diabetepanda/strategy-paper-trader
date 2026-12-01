# -*- coding: utf-8 -*-
"""跌深反彈 ETF 組合（ag_bt71 版本 2：只留 ETF，共 38 格、16 檔美股 ETF）。
進出場與排序邏輯與 ~/bt_work/ag_bt70/engine70.py、~/bt_work/ag_bt71/run71.py、
~/bt_work/ag_bt71/check/run_check71.py 的版本 2 完全一致：
- 成員：原 9 個基礎策略 + ag_bt71 新過關格裡標的是 ETF 的 29 格，合計 38 格（排除所有美股個股）。
- 每格用日線收盤價判斷訊號，隔天開盤成交。
- 整個組合最多同時持有 5 檔，平均分倉（1 倍每格 20%、2 倍每格 40%）。
- 同時有訊號且格子不夠時，挑 IBS（IBS / 連跌策略）或 RSI2/100（RSI2 策略）最低的。
- 出場先於進場，先釋放格子；雙邊成本各 5bp；不加「同標的只能佔 1 格」限制。
"""
import math

# 38 個策略格（直接取自 ag_bt71/res/results71.json 的 base9 + new_passers，排除 asset_class == "Stock"）
CELLS_V2 = [
    {"cell_id": "BASE_QQQ_IBS", "market": "QQQ", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "BASE_SMH_3DN", "market": "SMH", "strategy": "3DownDays", "params": {"dn": 3, "mh": 7}},
    {"cell_id": "BASE_SMH_IBS", "market": "SMH", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "BASE_QQQ_RSI2_15", "market": "QQQ", "strategy": "RSI2", "params": {"thr": 15, "mh": 10}},
    {"cell_id": "BASE_SPY_RSI2_15", "market": "SPY", "strategy": "RSI2", "params": {"thr": 15, "mh": 10}},
    {"cell_id": "BASE_EWT_RSI2_10", "market": "EWT", "strategy": "RSI2", "params": {"thr": 10, "mh": 10}},
    {"cell_id": "BASE_IWM_IBS", "market": "IWM", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "BASE_DIA_IBS", "market": "DIA", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "BASE_XLE_3DN", "market": "XLE", "strategy": "3DownDays", "params": {"dn": 3, "mh": 7}},
    {"cell_id": "A2_IBS_SMH_30", "market": "SMH", "strategy": "IBS_Relax", "params": {"lo": 0.3, "hi": 0.8, "mh": 5}},
    {"cell_id": "A2_IBS_XLE_30", "market": "XLE", "strategy": "IBS_Relax", "params": {"lo": 0.3, "hi": 0.8, "mh": 5}},
    {"cell_id": "A2_IBS_SMH_25", "market": "SMH", "strategy": "IBS_Relax", "params": {"lo": 0.25, "hi": 0.8, "mh": 5}},
    {"cell_id": "A2_IBS_XLE_25", "market": "XLE", "strategy": "IBS_Relax", "params": {"lo": 0.25, "hi": 0.8, "mh": 5}},
    {"cell_id": "A1_IBS_XBI_20", "market": "XBI", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "A1_IBS_KRE_20", "market": "KRE", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "A1_IBS_XME_20", "market": "XME", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "A1_IBS_XLB_20", "market": "XLB", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "A1_IBS_XLI_20", "market": "XLI", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "A1_IBS_XLP_20", "market": "XLP", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
    {"cell_id": "A2_2DN_QQQ_h7", "market": "QQQ", "strategy": "2DownDays", "params": {"dn": 2, "mh": 7}},
    {"cell_id": "A2_RSI2_SPY_25", "market": "SPY", "strategy": "RSI2_Relax", "params": {"thr": 25, "mh": 10}},
    {"cell_id": "A2_2DN_SMH_h7", "market": "SMH", "strategy": "2DownDays", "params": {"dn": 2, "mh": 7}},
    {"cell_id": "A2_RSI2_QQQ_25", "market": "QQQ", "strategy": "RSI2_Relax", "params": {"thr": 25, "mh": 10}},
    {"cell_id": "A2_RSI2_SMH_25", "market": "SMH", "strategy": "RSI2_Relax", "params": {"thr": 25, "mh": 10}},
    {"cell_id": "A2_RSI2_QQQ_20", "market": "QQQ", "strategy": "RSI2_Relax", "params": {"thr": 20, "mh": 10}},
    {"cell_id": "A2_RSI2_SPY_20", "market": "SPY", "strategy": "RSI2_Relax", "params": {"thr": 20, "mh": 10}},
    {"cell_id": "A2_RSI2_SMH_20", "market": "SMH", "strategy": "RSI2_Relax", "params": {"thr": 20, "mh": 10}},
    {"cell_id": "A1_RSI2_IGV_15", "market": "IGV", "strategy": "RSI2", "params": {"thr": 15, "mh": 10}},
    {"cell_id": "A1_RSI2_XLY_15", "market": "XLY", "strategy": "RSI2", "params": {"thr": 15, "mh": 10}},
    {"cell_id": "A1_RSI2_XLI_15", "market": "XLI", "strategy": "RSI2", "params": {"thr": 15, "mh": 10}},
    {"cell_id": "A1_RSI2_EWT_15", "market": "EWT", "strategy": "RSI2", "params": {"thr": 15, "mh": 10}},
    {"cell_id": "A1_RSI2_SOXX_15", "market": "SOXX", "strategy": "RSI2", "params": {"thr": 15, "mh": 10}},
    {"cell_id": "A1_RSI2_XLY_10", "market": "XLY", "strategy": "RSI2", "params": {"thr": 10, "mh": 10}},
    {"cell_id": "A1_RSI2_XLI_10", "market": "XLI", "strategy": "RSI2", "params": {"thr": 10, "mh": 10}},
    {"cell_id": "A1_3DN_IGV_h7", "market": "IGV", "strategy": "3DownDays", "params": {"dn": 3, "mh": 7}},
    {"cell_id": "A1_RSI2_IGV_10", "market": "IGV", "strategy": "RSI2", "params": {"thr": 10, "mh": 10}},
    {"cell_id": "A1_3DN_SOXX_h7", "market": "SOXX", "strategy": "3DownDays", "params": {"dn": 3, "mh": 7}},
    {"cell_id": "A1_RSI2_SOXX_10", "market": "SOXX", "strategy": "RSI2", "params": {"thr": 10, "mh": 10}},
]

TICKERS_V2 = sorted({c["market"] for c in CELLS_V2})

DEFAULT_PARAMS = {
    "leverage": 1.0,
    "max_pos": 5,
    "cost_bps": 5.0,
}

STRATEGY_NAME = "跌深反彈 ETF 組合"


def strategy_name(params=None):
    lev = float((params or {}).get("leverage", 1.0))
    lev_label = f"{int(lev)} 倍" if lev == int(lev) else f"{lev:g} 倍"
    return f"跌深反彈 ETF 組合（{lev_label}）"


def backtest_ref(params=None):
    """歷史回測參考數字（對應 ag_bt71/check/report_check.txt 版本 2：只留 ETF）。"""
    lev = float((params or {}).get("leverage", 1.0))
    if lev >= 1.5:
        return {
            "label": "歷史回測參考（2005–2026，非實盤績效）",
            "cagr_pct": 31.53,
            "max_drawdown_pct": 60.21,
            "win_rate_pct": 62.40,
            "trades_per_month": 23.83,
            "slot_pct": 40,
            "leverage": 2,
        }
    return {
        "label": "歷史回測參考（2005–2026，非實盤績效）",
        "cagr_pct": 16.51,
        "max_drawdown_pct": 33.11,
        "win_rate_pct": 62.40,
        "trades_per_month": 23.83,
        "slot_pct": 20,
        "leverage": 1,
    }


def rules_zh(params=None):
    lev = float((params or {}).get("leverage", 1.0))
    max_pos = int((params or {}).get("max_pos", 5))
    slot_pct = int(round((lev / max_pos) * 100))
    lev_label = f"{int(lev)} 倍" if lev == int(lev) else f"{lev:g} 倍"
    ref = backtest_ref(params)
    ref_line = (
        f"• 1 倍版本歷史回測：年化報酬 {ref['cagr_pct']:.2f}%、最大回撤 {ref['max_drawdown_pct']:.2f}%、"
        f"勝率 {ref['win_rate_pct']:.2f}%、每月開單 {ref['trades_per_month']:.2f} 筆。"
        if lev < 1.5 else
        f"• 2 倍版本歷史回測：年化報酬 {ref['cagr_pct']:.2f}%、最大回撤 {ref['max_drawdown_pct']:.2f}%、"
        f"勝率 {ref['win_rate_pct']:.2f}%、每月開單 {ref['trades_per_month']:.2f} 筆。"
    )
    return (
        f"【策略概念】美股純 ETF 短線跌深反彈組合（{lev_label}槓桿，對應回測「版本 2：只留 ETF」）。\n"
        f"• 成員：共 38 個策略格，涵蓋 16 檔美股 ETF（{', '.join(TICKERS_V2)}），排除所有單一個股。\n"
        "• 三種進出場訊號（全部只做多，美股收盤後判斷、隔天開盤成交）：\n"
        "  1. IBS 跌深反彈：日內位置 IBS = (收盤 - 最低) / (最高 - 最低) 低於門檻（0.20 / 0.25 / 0.30）買進；IBS > 0.80 或持有滿 5 個交易日賣出。\n"
        "  2. RSI(2) 超賣反彈：收盤價高於 200 日均線且 2 日 Wilder RSI 低於門檻（10 / 15 / 20 / 25）買進；收盤站回 5 日均線或持有滿 10 個交易日賣出。\n"
        "  3. 連跌反彈（2 天 / 3 天）：收盤價高於 200 日均線且連續 2 天或 3 天收低買進；收盤突破前一日最高價或持有滿 7 個交易日賣出。\n"
        f"• 倉位與排序：整個組合最多同時持有 {max_pos} 檔，每格固定分倉 {slot_pct}% 資金（總曝險上限 {int(round(lev * 100))}%）。\n"
        "  出場永遠先於進場（先釋放格子）；同日訊號超過可用格子數時，優先挑 IBS（IBS / 連跌策略）或 RSI2/100（RSI2 策略）最低者進場。\n"
        "  不限制同標的重複進場（不同策略格可同時持有同一檔 ETF）。\n"
        "• 交易成本：買進與賣出各計 5bp（0.05%），資料來源為 Yahoo Finance 還原除權息日線。\n\n"
        f"【歷史回測參考（非實盤績效，起始紙上模擬從上線日開始）】\n{ref_line}"
    )


def compute_wilder_rsi(closes, period=2):
    """與 ag_bt70/engine70.py 完全一致的 Wilder RSI（pandas ewm(alpha=1/period, min_periods=period, adjust=False)）。
    純 Python 實作，不強制依賴 pandas 就能做單元測試；數學與 pandas ewm 完全等價。"""
    n = len(closes)
    out = [None] * n
    if n == 0:
        return out
    alpha = 1.0 / float(period)
    avg_gain = None
    avg_loss = None
    valid_cnt = 0
    for i in range(1, n):
        c_prev = closes[i - 1]
        c_cur = closes[i]
        if c_prev is None or c_cur is None or math.isnan(c_prev) or math.isnan(c_cur):
            continue
        delta = c_cur - c_prev
        gain = delta if delta > 0.0 else 0.0
        loss = -delta if delta < 0.0 else 0.0
        if avg_gain is None:
            avg_gain = gain
            avg_loss = loss
            valid_cnt = 1
        else:
            avg_gain = alpha * gain + (1.0 - alpha) * avg_gain
            avg_loss = alpha * loss + (1.0 - alpha) * avg_loss
            valid_cnt += 1
        if valid_cnt >= period:
            if avg_loss == 0.0:
                out[i] = 100.0 if avg_gain > 0.0 else 50.0
            else:
                rs = avg_gain / avg_loss
                out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def compute_ibs(highs, lows, closes):
    """與 ag_bt70/engine70.py 完全一致的 IBS = (Close - Low) / (High - Low)。"""
    n = len(closes)
    out = [None] * n
    for i in range(n):
        h, l, c = highs[i], lows[i], closes[i]
        rng = h - l
        if rng == 0.0 or math.isnan(rng):
            out[i] = None
        else:
            out[i] = (c - l) / rng
    return out


def _rolling_sma(values, window):
    n = len(values)
    out = [None] * n
    if n < window:
        return out
    s = 0.0
    for i in range(n):
        s += values[i]
        if i >= window:
            s -= values[i - window]
        if i >= window - 1:
            out[i] = s / window
    return out


def precompute_indicators(bars):
    """bars: 依日期遞增排序的 list of dict: {date, open, high, low, close}。
    回傳與 ag_bt71/run71.py precompute_indicators 完全一致的指標 dict。"""
    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    lows = [float(b["low"]) for b in bars]
    n = len(bars)

    sma200 = _rolling_sma(closes, 200)
    sma5 = _rolling_sma(closes, 5)
    rsi2 = compute_wilder_rsi(closes, 2)
    ibs = compute_ibs(highs, lows, closes)

    down2 = [False] * n
    down3 = [False] * n
    prev_high = [None] * n
    for i in range(n):
        if i >= 1:
            prev_high[i] = highs[i - 1]
        if i >= 2:
            down2[i] = (closes[i] < closes[i - 1]) and (closes[i - 1] < closes[i - 2])
        if i >= 3:
            down3[i] = down2[i] and (closes[i - 2] < closes[i - 3])

    return {
        "dates": [b["date"] for b in bars],
        "open": [float(b["open"]) for b in bars],
        "close": closes,
        "sma200": sma200,
        "sma5": sma5,
        "rsi2": rsi2,
        "ibs": ibs,
        "down2": down2,
        "down3": down3,
        "prev_high": prev_high,
    }


def build_signals(ind, strat_type, params):
    """與 ag_bt71/run71.py build_signals 完全一致。
    回傳 (esig_list, xsig_list, max_hold, score_list)。"""
    closes = ind["close"]
    n = len(closes)
    esig = [False] * n
    xsig = [False] * n
    score = [None] * n
    mh = int(params["mh"])

    if strat_type in ("IBS", "IBS_Relax"):
        lo = float(params["lo"])
        hi = float(params["hi"])
        ibs = ind["ibs"]
        for i in range(n):
            v = ibs[i]
            if v is not None:
                esig[i] = v < lo
                xsig[i] = v > hi
                score[i] = v
    elif strat_type in ("RSI2", "RSI2_Relax"):
        thr = float(params["thr"])
        sma200 = ind["sma200"]
        sma5 = ind["sma5"]
        rsi2 = ind["rsi2"]
        for i in range(n):
            c = closes[i]
            s200 = sma200[i]
            s5 = sma5[i]
            r2 = rsi2[i]
            if s200 is not None and r2 is not None:
                esig[i] = (c > s200) and (r2 < thr)
            if s5 is not None:
                xsig[i] = c > s5
            if r2 is not None:
                score[i] = r2 / 100.0
    elif strat_type in ("3DownDays", "2DownDays"):
        dn = int(params["dn"])
        dmask = ind["down3"] if dn == 3 else ind["down2"]
        sma200 = ind["sma200"]
        prev_high = ind["prev_high"]
        ibs = ind["ibs"]
        for i in range(n):
            c = closes[i]
            s200 = sma200[i]
            ph = prev_high[i]
            if s200 is not None:
                esig[i] = (c > s200) and dmask[i]
            if ph is not None:
                xsig[i] = c > ph
            score[i] = ibs[i]
    else:
        raise ValueError(f"Unknown strat_type: {strat_type}")

    return esig, xsig, mh, score

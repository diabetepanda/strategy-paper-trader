# -*- coding: utf-8 -*-
"""OKX 公開 API（完全不需要登入、API 金鑰、密碼、Secrets）。
端點：/api/v5/market/candles、history-candles、/api/v5/public/mark-price、
/api/v5/public/funding-rate-history。只用標準庫 urllib。"""
import json
import time
import urllib.request
import urllib.error

BASE = "https://www.okx.com"
TIMEOUT = 15


def _get(path, params=None):
    url = BASE + path
    if params:
        qs = "&".join(f"{k}={v}" for k, v in params.items())
        url += "?" + qs
    req = urllib.request.Request(url, headers={"User-Agent": "strategy-paper-trader/1.0"})
    last_err = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001 - 網路不穩就重試 3 次
            last_err = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"OKX 公開 API 讀取失敗 {url}: {last_err}")


def parse_candles(data):
    """OKX K 線原始 row：[ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]。
    只要 confirm == "1" 的已收盤 K 線；回傳依 ts 遞增排序。"""
    out = []
    for row in data or []:
        if len(row) < 9:
            continue
        if str(row[8]) != "1":
            continue
        out.append({"ts": int(row[0]), "open": float(row[1]), "high": float(row[2]),
                    "low": float(row[3]), "close": float(row[4]), "volume": float(row[5]) if row[5] else 0.0,
                    # row[7] 是 volCcyQuote（以 USDT 計價的成交額），G1L 幣池排名用它；
                    # 沒有就當 0，不影響舊帳戶
                    "quote_volume": float(row[7]) if len(row) > 7 and row[7] else 0.0,
                    "confirm": "1"})
    out.sort(key=lambda c: c["ts"])
    return out


def fetch_candles(inst_id, bar, limit=100, before=None, after=None):
    """抓一頁 K 線（最新在前是 OKX 原始順序，這裡回傳已排序、只含已收盤）。"""
    params = {"instId": inst_id, "bar": bar, "limit": str(limit)}
    if before is not None:
        params["before"] = str(before)
    if after is not None:
        params["after"] = str(after)
    resp = _get("/api/v5/market/candles", params)
    if resp.get("code") != "0":
        raise RuntimeError(f"OKX candles 錯誤 {inst_id} {bar}: {resp}")
    return parse_candles(resp.get("data"))


def fetch_history_candles(inst_id, bar, limit=100, before=None, after=None):
    params = {"instId": inst_id, "bar": bar, "limit": str(limit)}
    if before is not None:
        params["before"] = str(before)
    if after is not None:
        params["after"] = str(after)
    resp = _get("/api/v5/market/history-candles", params)
    if resp.get("code") != "0":
        raise RuntimeError(f"OKX history-candles 錯誤 {inst_id} {bar}: {resp}")
    return parse_candles(resp.get("data"))


def _fetch_history_raw(inst_id, bar, limit=100, after=None):
    """抓一頁 history-candles 的「原始」回傳（未過濾 confirm），供分頁迴圈判斷。
    OKX 官方定義：after = 只回傳比該 ts 更舊（更早）的資料；before = 只回傳更新的資料。
    所以往前（更舊）翻頁要用 after=最舊一根的 ts，絕對不能用 before。"""
    params = {"instId": inst_id, "bar": bar, "limit": str(limit)}
    if after is not None:
        params["after"] = str(after)
    resp = _get("/api/v5/market/history-candles", params)
    if resp.get("code") != "0":
        raise RuntimeError(f"OKX history-candles 錯誤 {inst_id} {bar}: {resp}")
    return resp.get("data") or []


def fetch_candles_back(inst_id, bar, count, end_before=None):
    """往回抓足夠歷史暖機（例如 4H 至少 600 根）。用 history-candles 分頁往前抓，
    回傳依 ts 遞增、只含已收盤的 K 線。end_before：只抓 ts < end_before 的（不含未收盤的最新根）。
    修正：用 after=最舊一根 ts 往前翻頁；只有「OKX 原始回傳是空的」才停，
    不能用「過濾後不滿 100 根」當停止條件（濾掉未收盤那根後常常只剩 99 根）。"""
    got = []
    dedup = {}
    cursor = end_before  # after 游標：下一頁只拿比它更舊的
    max_pages = count // 100 + 10  # 安全上限，避免無限迴圈
    for _ in range(max_pages):
        if len(dedup) >= count:
            break
        raw = _fetch_history_raw(inst_id, bar, limit=100, after=cursor)
        if not raw:
            break  # 只有原始回傳為空才停
        page = parse_candles(raw)
        for c in page:
            dedup[c["ts"]] = c
        # 下一頁往更舊翻：after = 這頁原始資料裡最舊一根的 ts
        cursor = min(int(row[0]) for row in raw)
        time.sleep(0.15)
    got = sorted(dedup.values(), key=lambda c: c["ts"])
    return got[-count:]


def fetch_mark_price(inst_id):
    resp = _get("/api/v5/public/mark-price", {"instType": "SWAP", "instId": inst_id})
    if resp.get("code") != "0" or not resp.get("data"):
        raise RuntimeError(f"OKX mark-price 錯誤 {inst_id}: {resp}")
    return float(resp["data"][0]["markPx"])


def fetch_funding_rates(inst_id, limit=100):
    """回傳 list：[{"fundingTime": int(ms), "fundingRate": float}] 依時間遞增。"""
    resp = _get("/api/v5/public/funding-rate-history", {"instId": inst_id, "limit": str(limit)})
    if resp.get("code") != "0":
        raise RuntimeError(f"OKX funding-rate 錯誤 {inst_id}: {resp}")
    out = []
    for row in resp.get("data") or []:
        out.append({"fundingTime": int(row["fundingTime"]), "fundingRate": float(row["fundingRate"])})
    out.sort(key=lambda r: r["fundingTime"])
    return out

# -*- coding: utf-8 -*-
import unittest
from unittest import mock

import okx
from okx import parse_candles
from config import load_accounts
from indicators import synthesize_daily_utc
from tests.helpers import candle, BASE_TS


class TestOKXParse(unittest.TestCase):
    def test_only_confirmed_candles(self):
        # OKX row: [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
        data = [
            [str(BASE_TS), "100", "101", "99", "100", "1", "1", "1", "1"],
            [str(BASE_TS + 3600000), "100", "101", "99", "100", "1", "1", "1", "0"],  # 未收盤，捨棄
            [str(BASE_TS + 7200000), "100", "101", "99", "100", "1", "1", "1", "1"],
        ]
        out = parse_candles(data)
        self.assertEqual([c["ts"] for c in out], [BASE_TS, BASE_TS + 7200000])
        self.assertTrue(all(c["confirm"] == "1" for c in out))

    def test_sorted_ascending(self):
        data = [
            [str(BASE_TS + 7200000), "100", "101", "99", "100", "1", "1", "1", "1"],
            [str(BASE_TS), "100", "101", "99", "100", "1", "1", "1", "1"],
        ]
        out = parse_candles(data)
        self.assertEqual(out[0]["ts"], BASE_TS)


class TestConfig(unittest.TestCase):
    def test_exactly_six_kept_accounts(self):
        # 2026-12-01 下架 10 個帳戶（回測扣掉手續費後沒有穩定獲利），保留原本 6 個加密貨幣帳戶，
        # 再加上 2 個美股跌深反彈 ETF 組合（etf-dip-1x、etf-dip-2x），共 8 個帳戶。
        accounts = load_accounts()
        self.assertEqual(
            [a["id"] for a in accounts],
            ["keltner-btc-4h", "keltner-eth-4h", "dualthrust-sol-1h",
             "g1l-12h", "v2x-12h", "v2xtp-12h", "etf-dip-1x", "etf-dip-2x"])
        self.assertEqual(len(accounts), 8)
        removed = {"keltner-sol-4h", "keltner-bnb-4h", "dualthrust-btc-1h",
                   "bollinger-eth-4h", "bollinger-sol-4h",
                   "rbreaker-btc-1h", "rbreaker-eth-1h", "rbreaker-sol-1h",
                   "psar-eth-4h", "psar-sol-4h"}
        self.assertTrue(removed.isdisjoint({a["id"] for a in accounts}))
        singles = [a for a in accounts if a.get("kind") not in ("portfolio", "etf_portfolio")]
        self.assertEqual(len(singles), 3)
        by_strategy = {}
        for a in singles:
            by_strategy.setdefault(a["strategy"], []).append(a["symbol"])
        self.assertEqual(sorted(by_strategy["keltner"]),
                         ["BTC-USDT-SWAP", "ETH-USDT-SWAP"])
        self.assertEqual(sorted(by_strategy["dual_thrust"]), ["SOL-USDT-SWAP"])
        for a in singles:
            self.assertTrue(a["id"])
            self.assertIn(a["timeframe"], ("1H", "4H"))
            self.assertTrue(a["symbol"].endswith("-USDT-SWAP"))
        pf = [a for a in accounts if a.get("kind") == "portfolio"]
        self.assertEqual(len(pf), 3)
        self.assertEqual([a["id"] for a in pf], ["g1l-12h", "v2x-12h", "v2xtp-12h"])
        for a in pf:
            self.assertEqual(a["timeframe"], "12H")
        v2x = [a for a in pf if a["id"] == "v2x-12h"][0]
        v2xtp = [a for a in pf if a["id"] == "v2xtp-12h"][0]
        # V2X 與 V2XTP 除了 partial_tp_r，其他參數完全相同
        self.assertIsNone(v2x["params"]["partial_tp_r"])
        self.assertEqual(v2xtp["params"]["partial_tp_r"], 5)
        p1 = dict(v2x["params"]); p2 = dict(v2xtp["params"])
        p1.pop("partial_tp_r"); p2.pop("partial_tp_r")
        self.assertEqual(p1, p2)
        self.assertEqual(len(pf[0]["coins"].split(",")), 40)
        etf = [a for a in accounts if a.get("kind") == "etf_portfolio"]
        self.assertEqual([a["id"] for a in etf], ["etf-dip-1x", "etf-dip-2x"])
        self.assertEqual([a["params"]["leverage"] for a in etf], [1.0, 2.0])

class TestFetchCandlesBack(unittest.TestCase):
    def test_paginates_with_after_and_stops_only_on_empty_raw(self):
        # 模擬 OKX 分頁：共 700 根 1H K 線，每頁 100 根（最新在前），
        # 其中第 3 頁有一根未收盤（confirm="0"），過濾後該頁只剩 99 根。
        # 舊寫法會在 99 根那頁提早停、只抓到 99 根；新寫法要抓滿 600 根。
        total = 700
        rows = []
        for i in range(total):
            ts = BASE_TS + (total - 1 - i) * 3600000  # 最新在前
            confirm = "0" if i == 250 else "1"  # 第 3 頁裡的一根未收盤
            rows.append([str(ts), "100", "101", "99", "100", "1", "1", "1", confirm])
        calls = []

        def fake_raw(inst_id, bar, limit=100, after=None):
            calls.append(after)
            if after is None:
                page = rows[:limit]
            else:
                page = [r for r in rows if int(r[0]) < after][:limit]
            return page

        with mock.patch.object(okx, "_fetch_history_raw", side_effect=fake_raw):
            out = okx.fetch_candles_back("BTC-USDT-SWAP", "1H", 600)
        # 抓滿 600 根、不重複、依時間遞增
        self.assertEqual(len(out), 600)
        tss = [c["ts"] for c in out]
        self.assertEqual(len(set(tss)), 600)
        self.assertEqual(tss, sorted(tss))
        self.assertTrue(all(c["confirm"] == "1" for c in out))
        # 沒有在 99 根那頁提早停：要翻到第 7 頁才湊滿 600 根已收盤
        self.assertEqual(len(calls), 7)
        # 往前翻頁用 after=最舊一根的 ts，游標遞減（第一次沒有 after）
        self.assertIsNone(calls[0])
        self.assertTrue(all(calls[i] < calls[i - 1] for i in range(2, len(calls))))

    def test_stops_when_raw_page_empty(self):
        calls = []

        def fake_raw(inst_id, bar, limit=100, after=None):
            calls.append(after)
            return []  # OKX 原始回傳空的 → 停

        with mock.patch.object(okx, "_fetch_history_raw", side_effect=fake_raw):
            out = okx.fetch_candles_back("BTC-USDT-SWAP", "1H", 600)
        self.assertEqual(out, [])
        self.assertEqual(len(calls), 1)

    def test_utc_daily_not_hk_daily(self):
        # 同一批 1H K 線用 UTC 合成日 K：香港時間 00:00 的那根（UTC 前一日 16:00）
        # 應歸到前一個 UTC 日，不是當日
        cs = [candle(BASE_TS + i * 3600000, 100, 101, 99, 100) for i in range(48)]
        days = synthesize_daily_utc(cs)
        self.assertEqual(days[0]["date"], "2026-01-01")
        self.assertEqual(days[1]["date"], "2026-01-02")
        self.assertEqual(len(days), 2)


if __name__ == "__main__":
    unittest.main()

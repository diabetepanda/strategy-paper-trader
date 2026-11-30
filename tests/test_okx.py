# -*- coding: utf-8 -*-
import unittest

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
    def test_fourteen_accounts_claim_vs_list(self):
        # 規格標題寫 14 個，但逐項列出的幣種加總是 13 個（4+2+2+3+2）。
        # 這裡驗證「明確列出的」帳戶數，並記錄這個落差，程式不自行多加帳戶。
        accounts = load_accounts()
        self.assertEqual(len(accounts), 13)
        by_strategy = {}
        for a in accounts:
            by_strategy.setdefault(a["strategy"], []).append(a["symbol"])
        self.assertEqual(sorted(by_strategy["keltner"]),
                         ["BNB-USDT-SWAP", "BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"])
        self.assertEqual(sorted(by_strategy["dual_thrust"]), ["BTC-USDT-SWAP", "SOL-USDT-SWAP"])
        self.assertEqual(sorted(by_strategy["bollinger_ema"]), ["ETH-USDT-SWAP", "SOL-USDT-SWAP"])
        self.assertEqual(sorted(by_strategy["rbreaker"]),
                         ["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"])
        self.assertEqual(sorted(by_strategy["psar_ema"]), ["ETH-USDT-SWAP", "SOL-USDT-SWAP"])
        for a in accounts:
            self.assertTrue(a["id"])
            self.assertIn(a["timeframe"], ("1H", "4H"))
            self.assertTrue(a["symbol"].endswith("-USDT-SWAP"))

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

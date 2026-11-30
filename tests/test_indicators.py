# -*- coding: utf-8 -*-
import math
import unittest

from indicators import (ema_series, atr_series, bollinger_series, psar_series,
                        synthesize_daily_utc, complete_daily_utc, utc_day_key)
from tests.helpers import series, candle, BASE_TS


class TestEMA(unittest.TestCase):
    def test_ema_seed_is_sma_and_standard_formula(self):
        cs = series([10, 11, 12, 13, 14, 15])
        out = ema_series(cs, 3)
        self.assertIsNone(out[0])
        self.assertIsNone(out[1])
        self.assertAlmostEqual(out[2], 11.0)  # SMA(10,11,12)
        k = 2 / 4
        self.assertAlmostEqual(out[3], 13 * k + 11 * (1 - k))
        self.assertAlmostEqual(out[4], 14 * k + out[3] * (1 - k))

    def test_ema_insufficient_returns_none(self):
        self.assertEqual(ema_series(series([1, 2]), 5), [None, None])


class TestATR(unittest.TestCase):
    def test_atr_wilder_smoothing(self):
        # TR 已知：每根 high-low=2，prev close 差 0 → TR=2，ATR 應維持 2
        cs = [candle(BASE_TS + i * 3600000, 100, 101, 99, 100) for i in range(6)]
        out = atr_series(cs, 3)
        self.assertIsNone(out[0])
        self.assertAlmostEqual(out[3], 2.0)
        self.assertAlmostEqual(out[5], 2.0)

    def test_atr_uses_prev_close_gap(self):
        cs = [candle(BASE_TS, 100, 101, 99, 100),
              candle(BASE_TS + 3600000, 110, 111, 109, 110)]
        # TR = max(2, |111-100|=11, |109-100|=9) = 11；period=1 時種子就是 TR
        out = atr_series(cs, 1)
        self.assertAlmostEqual(out[1], 11.0)


class TestBollinger(unittest.TestCase):
    def test_bollinger_population_std(self):
        # 20 根：19 根 100 + 1 根 120 → SMA=101，母體變異數 = (19*1 + 361)/20 = 19
        closes = [100] * 19 + [120]
        cs = series(closes)
        mid, up, lo = bollinger_series(cs, 20, 2.0)
        self.assertAlmostEqual(mid[19], 101.0)
        sd = math.sqrt(19.0)
        self.assertAlmostEqual(up[19], 101 + 2 * sd)
        self.assertAlmostEqual(lo[19], 101 - 2 * sd)

    def test_bollinger_sample_vs_population_differs(self):
        # 刻意確認用的是母體（分母 N）不是樣本（分母 N-1）
        closes = [100] * 19 + [120]
        cs = series(closes)
        _, up, _ = bollinger_series(cs, 20, 2.0)
        sample_sd = math.sqrt(380 / 19)
        self.assertNotAlmostEqual(up[19], 101 + 2 * sample_sd, places=5)


class TestPSAR(unittest.TestCase):
    def test_psar_flips_below_price_in_uptrend(self):
        closes = [100 + i * 0.5 for i in range(30)]  # 穩定上漲
        cs = series(closes)
        out = psar_series(cs)
        self.assertIsNotNone(out[-1])
        # 上漲趨勢後段 SAR 應在價格下方
        self.assertLess(out[-1], closes[-1])

    def test_psar_flips_above_price_in_downtrend(self):
        closes = [120 - i * 0.5 for i in range(30)]
        cs = series(closes)
        out = psar_series(cs)
        self.assertGreater(out[-1], closes[-1])


class TestUTCDay(unittest.TestCase):
    def test_utc_day_key_is_utc_not_hk(self):
        # 2026-01-01 00:30 UTC = 香港時間 08:30 同日；01-01 23:30 UTC = 香港 01-02 07:30
        # UTC 日界應以 UTC 為準：23:30 UTC 仍是 01-01，不是 01-02
        ts = int(__import__("datetime").datetime(2026, 1, 1, 23, 30, tzinfo=__import__("datetime").timezone.utc).timestamp() * 1000)
        self.assertEqual(utc_day_key(ts), "2026-01-01")

    def test_synthesize_daily_utc_groups_by_utc(self):
        # 1H K 線橫跨 UTC 午夜：23:00 UTC 一根、00:00 UTC 一根，應分成兩天
        cs = [
            candle(BASE_TS, 100, 101, 99, 100),  # 2026-01-01 00:00 UTC
            candle(BASE_TS + 23 * 3600000, 100, 102, 99, 101),  # 23:00
            candle(BASE_TS + 24 * 3600000, 101, 103, 100, 102),  # 隔日 00:00 UTC
            candle(BASE_TS + 25 * 3600000, 102, 104, 101, 103),
        ]
        days = synthesize_daily_utc(cs)
        self.assertEqual(len(days), 2)
        self.assertEqual(days[0]["date"], "2026-01-01")
        self.assertEqual(days[0]["high"], 102)
        self.assertEqual(days[1]["date"], "2026-01-02")
        self.assertEqual(days[1]["open"], 101)
        self.assertEqual(days[1]["close"], 103)

    def test_complete_daily_utc_drops_incomplete_day(self):
        # 第 1 天只有 2 根、第 2 天滿 24 根：合成日 K 要標 count，完整日只剩第 2 天
        cs = [candle(BASE_TS + i * 3600000, 100, 101, 99, 100) for i in range(2)]
        cs += [candle(BASE_TS + 24 * 3600000 + i * 3600000, 100, 101, 99, 100) for i in range(24)]
        days = synthesize_daily_utc(cs)
        self.assertEqual([d["count"] for d in days], [2, 24])
        complete = complete_daily_utc(cs, bars_per_day=24)
        self.assertEqual(len(complete), 1)
        self.assertEqual(complete[0]["date"], "2026-01-02")


if __name__ == "__main__":
    unittest.main()

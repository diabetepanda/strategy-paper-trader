# -*- coding: utf-8 -*-
import unittest
from datetime import datetime, timezone

from strategies import keltner, dual_thrust, bollinger_ema, rbreaker, psar_ema
from tests.helpers import series, candle, BASE_TS


def hourly_closes(closes):
    return series(closes)


class TestKeltner(unittest.TestCase):
    def test_entry_exit_and_flip(self):
        # 平盤 100 夠久暖機，再跳漲穿上軌 → 做多（只評估到穿越那一根，穿越只發生在當根）
        cs = hourly_closes([100] * 30 + [100, 105])
        sig = keltner.evaluate(cs, None, {}, {"ema_period": 20, "atr_period": 20,
                                              "atr_stop_period": 14, "channel_mult": 2.5, "stop_mult": 2.5})
        self.assertEqual(sig["action"], "long")
        self.assertGreater(sig["stop_distance"], 0)
        # 持多單、收盤跌回中軌下方 → 出場（用下跌序列）
        cs2 = hourly_closes([100] * 30 + [105, 110, 95, 90])
        # 讓 EMA 中軌仍在 ~100 附近，收盤 90 < 中軌
        sig2 = keltner.evaluate(cs2, {"direction": "long"}, {},
                                {"ema_period": 20, "atr_period": 20, "atr_stop_period": 14,
                                 "channel_mult": 2.5, "stop_mult": 2.5})
        self.assertIn(sig2["action"], ("exit", "flip_short"))
        # 規則說明存在且是中文
        self.assertIn("中軌", keltner.RULES_ZH)
        self.assertIn("2.5", keltner.RULES_ZH)


class TestDualThrust(unittest.TestCase):
    def _daily_1h(self):
        # 4 個先前 UTC 日：每天 24 根 1H；日 H=110 L=90 C=100（收 100），開 100
        # 今天：開 100，之後收盤往上衝
        cs = []
        ts = BASE_TS  # 2026-01-01 00:00 UTC
        for _day in range(4):
            for h in range(24):
                o = 100
                # 當天高低用中間幾根做出來，收盤固定 100
                hi, lo, cl = 100, 100, 100
                if h == 10:
                    hi, lo = 110, 90
                cs.append(candle(ts, o, hi, lo, cl))
                ts += 3600000
        # 今天：開 100
        for h in range(6):
            cl = 100 + h * 2  # 100,102,104,106,108,110
            cs.append(candle(ts, 100 if h == 0 else 100 + (h - 1) * 2,
                             max(100, cl) + 0.5, min(100, cl) - 0.5, cl))
            ts += 3600000
        return cs

    def test_long_above_upper(self):
        cs = self._daily_1h()
        # Range = max(110-95?, ...) 先前日 HC=100 LC=100, HH=110 LL=90 → Range=max(10,10)=10
        # 上軌 = 今天開 100 + 0.5*10 = 105；最後收盤 110 > 105 → 做多
        sig = dual_thrust.evaluate(cs, None, {}, {"lookback_days": 4, "k1": 0.5, "k2": 0.5,
                                                  "atr_period": 14, "stop_mult": 2.5})
        self.assertEqual(sig["action"], "long")
        self.assertIn("永遠在場", dual_thrust.RULES_ZH)

    def test_flip_when_opposite(self):
        cs = self._daily_1h()
        sig = dual_thrust.evaluate(cs, {"direction": "short"}, {},
                                   {"lookback_days": 4, "k1": 0.5, "k2": 0.5,
                                    "atr_period": 14, "stop_mult": 2.5})
        self.assertEqual(sig["action"], "flip_long")

    def test_incomplete_first_day_is_skipped(self):
        # 第 1 天只有 10 根（不完整，H=200 L=10 的極端價位）、接著 4 個完整日（H=110 L=90）、今天
        # 若把不完整那天算進去，Range 會被拉到 190、上軌 195，收盤 110 不會做多；
        # 正確做法是丟掉那天，只用 4 個完整日，Range=10、上軌=105，收盤 110 → 做多
        cs = []
        ts = BASE_TS  # 2026-01-01 00:00 UTC，不完整日：只有 10 根
        for h in range(10):
            hi, lo = (200, 10) if h == 5 else (100, 100)
            cs.append(candle(ts, 100, hi, lo, 100))
            ts += 3600000
        ts = BASE_TS + 24 * 3600000  # 從 01-02 00:00 開始，4 個完整日
        for _day in range(4):
            for h in range(24):
                hi, lo = (110, 90) if h == 10 else (100, 100)
                cs.append(candle(ts, 100, hi, lo, 100))
                ts += 3600000
        for h in range(6):  # 今天 01-06：收盤衝到 110
            cl = 100 + h * 2
            cs.append(candle(ts, 100 if h == 0 else 100 + (h - 1) * 2,
                             max(100, cl) + 0.5, min(100, cl) - 0.5, cl))
            ts += 3600000
        sig = dual_thrust.evaluate(cs, None, {}, {"lookback_days": 4, "k1": 0.5, "k2": 0.5,
                                                  "atr_period": 14, "stop_mult": 2.5})
        self.assertEqual(sig["action"], "long")


class TestBollinger(unittest.TestCase):
    def test_long_on_reenter_above_lower_and_above_ema200(self):
        closes = [100.0] * 210
        closes[-2] = 90.0   # 前一根跌到下軌下方（平盤時下軌≈100）
        closes[-1] = 101.0  # 這一根回到下軌之上，且 > EMA200（≈100）
        cs = hourly_closes(closes)
        sig = bollinger_ema.evaluate(cs, None, {}, {"bb_period": 20, "bb_mult": 2.0,
                                                    "ema_period": 200, "atr_period": 14, "stop_mult": 2.0})
        self.assertEqual(sig["action"], "long")
        self.assertEqual(sig["stop_mode"], "close")  # 策略 3 止損用收盤判斷

    def test_exit_at_middle(self):
        closes = [100.0] * 210 + [102.0]
        cs = hourly_closes(closes)
        sig = bollinger_ema.evaluate(cs, {"direction": "long"}, {},
                                     {"bb_period": 20, "bb_mult": 2.0, "ema_period": 200,
                                      "atr_period": 14, "stop_mult": 2.0})
        # 收盤 102 >= 中軌（≈100）→ 出場
        self.assertEqual(sig["action"], "exit")


class TestRBreaker(unittest.TestCase):
    def _candles(self, today_closes):
        # 前一日：24 根 1H，H=110 L=90 C=100；今天：today_closes
        cs = []
        ts = BASE_TS
        for h in range(24):
            hi, lo, cl = 100, 100, 100
            if h == 10:
                hi, lo = 110, 90
            cs.append(candle(ts, 100, hi, lo, cl))
            ts += 3600000
        for cl in today_closes:
            cs.append(candle(ts, cl, cl + 1, cl - 1, cl))
            ts += 3600000
        return cs

    def test_long_above_r3(self):
        # 前日 P=100, R3=130 → 今天收盤 131 做多
        cs = self._candles([100, 120, 131])
        sig = rbreaker.evaluate(cs, None, {}, {"atr_period": 14, "stop_mult": 2.5})
        self.assertEqual(sig["action"], "long")

    def test_incomplete_prev_day_is_skipped(self):
        # 前一天不完整（01-01 只有 10 根，H=200 L=10），再前一個完整日是 01-02（H=110 L=90 C=100）
        # 正確做法：用最近一個「完整」日算價位，P=100、R3=130，今天收盤 131 → 做多。
        # 若誤用不完整那天，R3 會變成 386 以上，不會做多。
        cs = []
        ts = BASE_TS
        for h in range(10):
            hi, lo = (200, 10) if h == 5 else (100, 100)
            cs.append(candle(ts, 100, hi, lo, 100))
            ts += 3600000
        ts = BASE_TS + 24 * 3600000
        for h in range(24):
            hi, lo = (110, 90) if h == 10 else (100, 100)
            cs.append(candle(ts, 100, hi, lo, 100))
            ts += 3600000
        for cl in [100, 120, 131]:
            cs.append(candle(ts, cl, cl + 1, cl - 1, cl))
            ts += 3600000
        sig = rbreaker.evaluate(cs, None, {}, {"atr_period": 14, "stop_mult": 2.5})
        self.assertEqual(sig["action"], "long")

    def test_flip_after_r2_then_below_r1(self):
        # 今天最高曾 > R2=120（第二根高 131），之後收盤 105 < R1=110 → 平多翻空
        cs = self._candles([100, 130, 105])
        # 注意：第二根 close 130 本身也會觸發？evaluate 只看最後一根：day_high 含 131 >120 且 close 105 <110
        sig = rbreaker.evaluate(cs, {"direction": "long"}, {}, {"atr_period": 14, "stop_mult": 2.5})
        self.assertEqual(sig["action"], "flip_short")


class TestPSAR(unittest.TestCase):
    def test_long_cross_sar_and_above_ema200(self):
        # 平盤後先小跌讓 SAR 翻到價格上方，再跳漲穿過 SAR（只評估到穿越那一根）
        closes = [100.0] * 210 + [99, 98, 101]
        cs = hourly_closes(closes)
        sig = psar_ema.evaluate(cs, None, {}, {"ema_period": 200, "atr_period": 14,
                                               "stop_mult": 3.0, "psar_start": 0.01,
                                               "psar_step": 0.01, "psar_max": 0.2})
        self.assertEqual(sig["action"], "long")
        self.assertGreater(sig["stop_distance"], 0)

    def test_rules_zh_present(self):
        for mod in (keltner, dual_thrust, bollinger_ema, rbreaker, psar_ema):
            self.assertTrue(mod.RULES_ZH.strip())
            self.assertTrue(hasattr(mod, "STRATEGY_NAME"))
            self.assertTrue(hasattr(mod, "evaluate"))


if __name__ == "__main__":
    unittest.main()

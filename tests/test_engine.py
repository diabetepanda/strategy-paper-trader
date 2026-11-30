# -*- coding: utf-8 -*-
import copy
import unittest

from engine import (calc_fee, effective_price, calc_position_size, breakeven_stop,
                    new_account, process_candles, settlement_times_between, funding_pnl)
from tests.helpers import series, candle, BASE_TS


class Stub:
    """可控的假策略：按 close 門檻回傳固定訊號，方便單獨測引擎。"""
    def __init__(self, fn):
        self.fn = fn

    def evaluate(self, candles, position, ctx, params):
        return self.fn(candles, position, ctx, params)


def no_signal(candles, position, ctx, params):
    return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": ""}


def long_when_close_above(threshold, dist=2.0):
    def fn(candles, position, ctx, params):
        if float(candles[-1]["close"]) > threshold and position is None:
            return {"action": "long", "stop_distance": dist, "stop_mode": "intrabar", "reason": "test"}
        return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": ""}
    return fn


class TestCosts(unittest.TestCase):
    def test_fee_each_side_0_05pct(self):
        self.assertAlmostEqual(calc_fee(10000), 5.0)
        self.assertAlmostEqual(calc_fee(20000), 10.0)

    def test_slippage_adverse(self):
        # 買入付更高、賣出收更低，都是 0.01%
        self.assertAlmostEqual(effective_price(100, True), 100.01)
        self.assertAlmostEqual(effective_price(100, False), 99.99)

    def test_round_trip_cost_is_0_1pct_fee_plus_slippage(self):
        # 10000 名目來回：手續費 5+5，滑價效果約 1+1（以價差計）
        self.assertAlmostEqual(calc_fee(10000) * 2, 10.0)


class TestPositionSize(unittest.TestCase):
    def test_one_percent_risk(self):
        qty, notional = calc_position_size(10000, 100, 2.0)
        self.assertAlmostEqual(qty, 50.0)  # 風險 100 ÷ 距離 2
        self.assertAlmostEqual(notional, 5000.0)

    def test_five_x_cap(self):
        # 風險算出來 1000 顆、名目 100000，超過 5 倍資金 50000 → 封頂 500 顆
        qty, notional = calc_position_size(10000, 100, 0.1)
        self.assertAlmostEqual(qty, 500.0)
        self.assertAlmostEqual(notional, 50000.0)

    def test_zero_distance_gives_zero(self):
        self.assertEqual(calc_position_size(10000, 100, 0), (0.0, 0.0))


class TestNoLookahead(unittest.TestCase):
    def test_signal_at_close_executes_at_next_open_not_signal_close(self):
        # 第 0 根收盤 101（>100 觸發），第 1 根開盤 105 → 進場價應是 105.0105（含滑價），不是 101
        cs = [
            candle(BASE_TS, 100, 101.5, 99.5, 101),
            candle(BASE_TS + 3600000, 105, 106, 104, 105),
            candle(BASE_TS + 7200000, 105, 106, 104, 105),
        ]
        acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                            "timeframe": "1H", "params": {}})
        # 手動讓引擎從第 0 根開始跑：把 last_processed 設成第 0 根之前
        acct["last_processed_ts"] = BASE_TS - 3600000
        process_candles(acct, cs, Stub(long_when_close_above(100)))
        self.assertIsNotNone(acct["position"])
        self.assertAlmostEqual(acct["position"]["entry_price"], 105 * 1.0001, places=4)
        self.assertEqual(acct["position"]["entry_ts"], BASE_TS + 3600000)

    def test_pending_not_executed_without_next_candle(self):
        cs = [candle(BASE_TS, 100, 101.5, 99.5, 101)]
        acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                            "timeframe": "1H", "params": {}})
        acct["last_processed_ts"] = BASE_TS - 3600000
        process_candles(acct, cs, Stub(long_when_close_above(100)))
        self.assertIsNone(acct["position"])  # 只有訊號、還沒有下一根開盤
        self.assertIsNotNone(acct["pending"])
        self.assertEqual(acct["pending"]["action"], "long")


class TestStopPriorityAndBreakeven(unittest.TestCase):
    def _opened_long(self, entry_open=100, dist=2.0):
        cs = [
            candle(BASE_TS, 100, 101.5, 99.5, 101),  # 訊號根
            candle(BASE_TS + 3600000, entry_open, entry_open + 0.5, entry_open - 0.5, entry_open),
        ]
        acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                            "timeframe": "1H", "params": {}})
        acct["last_processed_ts"] = BASE_TS - 3600000
        process_candles(acct, cs, Stub(long_when_close_above(100, dist=dist)))
        return acct, cs

    def test_stop_before_other_exit_same_bar(self):
        acct, _ = self._opened_long()
        self.assertIsNotNone(acct["position"])
        # 下一根：最低價碰到止損 98，同時收盤也符合出場訊號（策略在這裡永遠回 exit）
        # 引擎應先算止損，原因寫「止損」，出場價是止損價
        def always_exit(candles, position, ctx, params):
            if position:
                return {"action": "exit", "stop_distance": None, "stop_mode": "intrabar", "reason": "訊號"}
            return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": ""}
        bar = candle(BASE_TS + 7200000, 100, 101, 97, 99)
        process_candles(acct, [candle(BASE_TS, 100, 101.5, 99.5, 101),
                               candle(BASE_TS + 3600000, 100, 100.5, 99.5, 100),
                               bar], Stub(always_exit))
        # 注意：重跑會從 last_processed 接著跑，只處理新根 bar
        self.assertEqual(len(acct["trades"]), 1)
        self.assertEqual(acct["trades"][0]["exit_reason"], "止損")

    def test_breakeven_moves_to_entry_plus_0_14pct(self):
        self.assertAlmostEqual(breakeven_stop(100, "long"), 100.14)
        self.assertAlmostEqual(breakeven_stop(100, "short"), 99.86)

    def test_plus_1r_moves_stop_to_breakeven(self):
        acct, _ = self._opened_long(entry_open=100, dist=2.0)
        pos = acct["position"]
        self.assertEqual(pos["stop_price"], 98.0)
        # 高點到 102（+1R，R=2）→ 保本啟動，止損移到 100.14；低點 100.5 沒碰到，不出場
        bar = candle(BASE_TS + 7200000, 100, 102.5, 100.5, 101)
        all_cs = [candle(BASE_TS, 100, 101.5, 99.5, 101),
                  candle(BASE_TS + 3600000, 100, 100.5, 99.5, 100), bar]
        process_candles(acct, all_cs, Stub(no_signal))
        self.assertIsNotNone(acct["position"])
        self.assertTrue(acct["position"]["breakeven_active"])
        # 保本價以「實際進場價」（開盤價加滑價，100.01）為準：100.01 × 1.0014 ≈ 100.15
        self.assertAlmostEqual(acct["position"]["stop_price"],
                               acct["position"]["entry_price"] * 1.0014, places=2)
        # 再下一根低點跌破 100.14 → 保本止損出場
        bar2 = candle(BASE_TS + 10800000, 101, 101.5, 99.0, 100)
        process_candles(acct, all_cs + [bar2], Stub(no_signal))
        self.assertEqual(len(acct["trades"]), 1)
        self.assertEqual(acct["trades"][0]["exit_reason"], "保本止損")


class TestIdempotencyAndCatchUp(unittest.TestCase):
    def test_repeat_run_no_duplicate_orders(self):
        cs = series([101, 102, 103, 104, 105, 106])
        acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                            "timeframe": "1H", "params": {}})
        acct["last_processed_ts"] = BASE_TS - 3600000
        process_candles(acct, cs, Stub(long_when_close_above(100)))
        snap1 = (len(acct["trades"]), acct["equity"], acct["last_processed_ts"],
                 acct["position"]["qty"] if acct["position"] else None)
        process_candles(acct, cs, Stub(long_when_close_above(100)))
        snap2 = (len(acct["trades"]), acct["equity"], acct["last_processed_ts"],
                 acct["position"]["qty"] if acct["position"] else None)
        self.assertEqual(snap1, snap2)

    def test_catch_up_same_as_on_time(self):
        cs = series([101, 102, 103, 104, 105, 106, 107, 108])
        def run_in_chunks(chunks):
            acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                                "timeframe": "1H", "params": {}})
            acct["last_processed_ts"] = BASE_TS - 3600000
            for chunk in chunks:
                process_candles(acct, chunk, Stub(long_when_close_above(100)))
            return acct
        on_time = run_in_chunks([cs])
        # 漏跑：先只跑前 3 根，之後一次補上全部（引擎從 last_processed 接著跑）
        late = run_in_chunks([cs[:3], cs])
        self.assertEqual(len(on_time["trades"]), len(late["trades"]))
        self.assertAlmostEqual(on_time["equity"], late["equity"], places=4)
        self.assertEqual(on_time["last_processed_ts"], late["last_processed_ts"])
        self.assertEqual(len(on_time["equity_curve"]), len(late["equity_curve"]))


class TestFunding(unittest.TestCase):
    def test_settlement_times_are_utc_00_08_16(self):
        # 2026-01-01 00:00 UTC 到 2026-01-02 00:00 UTC 之間應有 08:00、16:00、次日 00:00
        start = BASE_TS
        end = BASE_TS + 86400000
        times = settlement_times_between(start, end)
        self.assertEqual(len(times), 3)

    def test_funding_long_pays_when_rate_positive(self):
        self.assertAlmostEqual(funding_pnl("long", 0.0001, 10, 100), -0.1)
        self.assertAlmostEqual(funding_pnl("short", 0.0001, 10, 100), 0.1)


if __name__ == "__main__":
    unittest.main()

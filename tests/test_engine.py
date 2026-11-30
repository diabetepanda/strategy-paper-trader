# -*- coding: utf-8 -*-
import copy
import unittest

from engine import (calc_fee, effective_price, calc_position_size, breakeven_stop,
                    new_account, process_candles, settlement_times_between, funding_pnl,
                    _append_curve, downsample_equity_curve, calc_stats)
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


class TestGapStopAndBreakevenDeferral(unittest.TestCase):
    def _opened_long(self, entry_open=100, dist=2.0):
        cs = [
            candle(BASE_TS, 100, 101.5, 99.5, 101),
            candle(BASE_TS + 3600000, entry_open, entry_open + 0.5, entry_open - 0.5, entry_open),
        ]
        acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                            "timeframe": "1H", "params": {}})
        acct["last_processed_ts"] = BASE_TS - 3600000
        process_candles(acct, cs, Stub(long_when_close_above(100, dist=dist)))
        return acct, cs

    def test_gap_stop_long_uses_open_not_stop_price(self):
        # 多單止損 98，下一根開盤就跳空到 95（已越過止損）：用開盤價 95 成交，不是止損價 98
        acct, cs = self._opened_long()
        bar = candle(BASE_TS + 7200000, 95, 96, 94, 95)
        process_candles(acct, cs + [bar], Stub(no_signal))
        self.assertEqual(len(acct["trades"]), 1)
        self.assertEqual(acct["trades"][0]["exit_reason"], "止損")
        self.assertAlmostEqual(acct["trades"][0]["exit_price"], 95 * 0.9999, places=2)

    def test_gap_stop_short_uses_open_not_stop_price(self):
        # 空單：訊號根收盤跌破門檻，下一根開盤 100 做空，止損 102；再下一根開盤跳空到 105
        def short_when(candles, position, ctx, params):
            if float(candles[-1]["close"]) < 100 and position is None:
                return {"action": "short", "stop_distance": 2.0, "stop_mode": "intrabar", "reason": "test"}
            return {"action": None, "stop_distance": None, "stop_mode": "intrabar", "reason": ""}
        cs = [
            candle(BASE_TS, 100, 101.5, 99.5, 99),
            candle(BASE_TS + 3600000, 100, 100.5, 99.5, 100),
        ]
        acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                            "timeframe": "1H", "params": {}})
        acct["last_processed_ts"] = BASE_TS - 3600000
        process_candles(acct, cs, Stub(short_when))
        self.assertIsNotNone(acct["position"])
        bar = candle(BASE_TS + 7200000, 105, 106, 104, 105)
        process_candles(acct, cs + [bar], Stub(no_signal))
        self.assertEqual(len(acct["trades"]), 1)
        self.assertEqual(acct["trades"][0]["exit_reason"], "止損")
        self.assertAlmostEqual(acct["trades"][0]["exit_price"], 105 * 1.0001, places=2)

    def test_same_bar_1r_and_breakeven_only_moves_stop_no_exit(self):
        # 同一根同時碰到 +1R（高點 102.5）和保本價（低點 99.5 < 保本止損 100.15）：
        # 保守做法：這根只把止損移到保本，不出場；下一根跌破才保本止損
        acct, cs = self._opened_long()
        bar = candle(BASE_TS + 7200000, 100, 102.5, 99.5, 101)
        process_candles(acct, cs + [bar], Stub(no_signal))
        self.assertEqual(len(acct["trades"]), 0)
        self.assertIsNotNone(acct["position"])
        self.assertTrue(acct["position"]["breakeven_active"])
        bar2 = candle(BASE_TS + 10800000, 101, 101.5, 99.0, 100)
        process_candles(acct, cs + [bar, bar2], Stub(no_signal))
        self.assertEqual(len(acct["trades"]), 1)
        self.assertEqual(acct["trades"][0]["exit_reason"], "保本止損")

    def test_close_mode_breakeven_same_bar_deferred(self):
        # 策略 3（收盤判斷）：R 只有 0.1，收盤 100.12 同時觸發 +1R 和保本價（100.14）
        # 這根只移止損不出場；下一根收盤跌破保本止損才在再下一根開盤出場
        acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                            "timeframe": "1H", "params": {}})
        acct["last_processed_ts"] = BASE_TS - 3600000
        acct["position"] = {"direction": "long", "entry_price": 100.0, "entry_ts": BASE_TS,
                            "qty": 50.0, "notional": 5000.0, "initial_stop": 99.9,
                            "stop_price": 99.9, "r": 0.1, "breakeven_active": False,
                            "funding_total": 0.0, "entry_fee": 0.0, "entry_reason": "test",
                            "stop_mode": "close"}
        bar1 = candle(BASE_TS, 100, 101, 100, 100.12)
        process_candles(acct, [bar1], Stub(no_signal))
        self.assertIsNotNone(acct["position"])
        self.assertTrue(acct["position"]["breakeven_active"])
        bar2 = candle(BASE_TS + 3600000, 100.12, 100.2, 99.9, 100.0)
        bar3 = candle(BASE_TS + 7200000, 100.0, 100.1, 99.9, 100.0)
        process_candles(acct, [bar1, bar2, bar3], Stub(no_signal))
        self.assertEqual(len(acct["trades"]), 1)
        self.assertEqual(acct["trades"][0]["exit_reason"], "保本止損")


class TestPeakDrawdownAndDownsample(unittest.TestCase):
    def test_peak_and_max_dd_survive_curve_truncation(self):
        acct = new_account({"id": "t", "strategy": "x", "symbol": "BTC-USDT-SWAP",
                            "timeframe": "1H", "params": {}})
        # 資金：10000 → 11000 → 10500 → 9000，最高 11000、最大回撤 (11000-9000)/11000
        for i, eq in enumerate([10000, 11000, 10500, 9000]):
            acct["equity"] = eq
            _append_curve(acct, candle(BASE_TS + i * 3600000, 100, 101, 99, 100))
        self.assertAlmostEqual(acct["peak_equity"], 11000.0)
        self.assertAlmostEqual(acct["max_drawdown_pct"], (11000 - 9000) / 11000 * 100, places=2)
        # 把資金曲線砍到只剩最後一點，calc_stats 仍用 state 存的值，不會少算
        acct["equity_curve"] = acct["equity_curve"][-1:]
        self.assertAlmostEqual(calc_stats(acct)["max_drawdown_pct"],
                               (11000 - 9000) / 11000 * 100, places=2)

    def test_downsample_keeps_peak_and_recent_points(self):
        curve = [{"ts": BASE_TS + i * 3600000, "equity": 10000 + i} for i in range(3000)]
        curve[100]["equity"] = 99999.0  # 舊資料裡的最高點，抽樣不能抽掉
        out = downsample_equity_curve(curve)
        self.assertLess(len(out), 2000)
        self.assertEqual(max(p["equity"] for p in out), 99999.0)
        self.assertEqual([p["ts"] for p in out], sorted(p["ts"] for p in out))
        # 最近 500 點全部保留
        self.assertEqual(out[-500:], curve[-500:])
        # 短曲線原樣回傳
        self.assertEqual(downsample_equity_curve(curve[:100]), curve[:100])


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

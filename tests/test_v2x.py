# -*- coding: utf-8 -*-
"""V2X / V2XTP 測試：三切法合成、穿越訊號、三濾網、時間停損、半倉停利、槓桿與部位大小。
12H K 線用自製 helper；V2X 的持倉鍵是「幣@切法」（例如 ETH@00）。
BTC 日線從 2026-01-01 起共 170 根，濾網 EMA150 才有足夠暖機。"""
import unittest

from indicators import synthesize_12h, synthesize_12h_utc
from portfolio import (new_portfolio_account, process_new_bars,
                       calc_portfolio_stats, _total_equity_at_open,
                       _total_notional_at_open)
from strategies import load_strategy
from strategies.v2x_ens import (entry_signal, entry_filters_ok, funding_ok,
                                altseason_ok, COINS, STRATEGY_NAME,
                                STRATEGY_NAME_TP, rules_zh, strategy_name,
                                SLICES, SLICE_OFFSETS)
from tests.test_g1l import (c12, flat12, breakout_bar, daily, filter_on_daily,
                            filter_off_daily, H12, BAR_START, BASE_TS)

STRAT = load_strategy("v2x_ens")
DAY = 86400000


def vcfg(coins=("BTC", "ETH"), tp=None, **over):
    params = {"ema_period": 15, "atr_period": 20, "atr_stop_period": 14,
              "channel_mult": 2.0, "stop_mult": 2.5, "risk_pct": 0.005,
              "risk_divisor": 3, "risk_base": "total_equity",
              "max_leverage": 1.5, "universe_top_n": 30, "turnover_days": 30,
              "partial_tp_r": tp, "time_stop_bars": 10, "slices": "00,04,08"}
    params.update(over)
    return {"id": "v2x-12h", "kind": "portfolio", "strategy": "v2x_ens",
            "symbol": "多幣組合 V2X", "timeframe": "12H", "coins": list(coins),
            "params": params}


def slice_bars(offset_hours, n_flat=40, breakout_close=105.0):
    """某一切法的 12H 序列：40 根平盤 + 1 根突破根。ts 從 BAR_START + offset 起。"""
    start = BAR_START + offset_hours * 3600000
    out = [c12(start + i * H12, 100.0, 100.5, 99.5, 100.0, 1000.0)
           for i in range(n_flat)]
    out.append(breakout_bar(start + n_flat * H12, close=breakout_close, qv=1000.0))
    return out


def eth_daily_rising():
    """ETH 日線一路漲、BTC 日線最後一根收盤 101（濾網開）：ETH/BTC 比值上升，山寨季濾網開。
    （BTC 最後一根只比前面高 1，避免比值在最後一根突然掉下去。）"""
    btc = daily([100.0] * 169 + [101.0])
    eth = daily([5.0 + i * 0.03 for i in range(170)])
    return eth, btc


def eth_daily_falling():
    """ETH 日線一路跌、BTC 日線最後一根收盤 101（濾網開）：比值下跌，山寨季濾網關。"""
    btc = daily([100.0] * 169 + [101.0])
    eth = daily([10.0 - i * 0.03 for i in range(170)])
    return eth, btc


def run_bar(st, by_coin, daily_candles, funding=None, eth_daily=None, turnover=None):
    process_new_bars(st, by_coin, daily_candles, funding or {},
                     eth_daily_candles=eth_daily, turnover_hist=turnover, strat=STRAT)


class TestSliceSynthesis(unittest.TestCase):
    def _h1(self, start_ts, n, price=100.0, qv=10.0):
        out = []
        for i in range(n):
            c = price + i * 0.1
            out.append(c12(start_ts + i * 3600000, c, c + 0.5, c - 0.5, c, qv))
        return out

    def test_offsets(self):
        # 測試 1：三種切法的時間正確
        cs = self._h1(BASE_TS, 72)
        out0 = synthesize_12h(cs, 0)
        out4 = synthesize_12h(cs, 4)
        out8 = synthesize_12h(cs, 8)
        self.assertEqual(out0[0]["ts"], BASE_TS)  # 00:00 UTC 開始
        self.assertEqual(out4[0]["ts"], BASE_TS + 4 * 3600000)  # 04:00 UTC 開始
        self.assertEqual(out8[0]["ts"], BASE_TS + 8 * 3600000)  # 08:00 UTC 開始
        # 04/16 那組的第一根涵蓋 12 根 1H（04:00–15:00），開盤是 04:00 那根、收盤是 15:00 那根
        self.assertEqual(out4[0]["count"], 12)
        self.assertAlmostEqual(out4[0]["open"], 100.4, places=6)
        self.assertAlmostEqual(out4[0]["close"], 101.5, places=6)
        self.assertAlmostEqual(out4[0]["quote_volume"], 120.0)
        self.assertEqual(out4[1]["ts"], BASE_TS + 16 * 3600000)
        # 00 切法和舊函數完全一樣（G1L 不受影響）
        self.assertEqual(out0, synthesize_12h_utc(cs))
        self.assertEqual(SLICES, ["00", "04", "08"])
        self.assertEqual(SLICE_OFFSETS, {"00": 0, "04": 4, "08": 8})

    def test_meta(self):
        self.assertEqual(len(COINS), 40)
        self.assertEqual(len(set(COINS)), 40)
        self.assertIn("分散切K", STRATEGY_NAME)
        self.assertIn("半倉停利", STRATEGY_NAME_TP)
        self.assertIn("半倉停利", rules_zh({"partial_tp_r": 5}))
        self.assertNotIn("半倉停利", rules_zh({"partial_tp_r": None}))
        self.assertEqual(strategy_name({"partial_tp_r": 5}), STRATEGY_NAME_TP)
        self.assertEqual(strategy_name({"partial_tp_r": None}), STRATEGY_NAME)


class TestCrossoverSignal(unittest.TestCase):
    def test_crossover_only(self):
        # 測試 2：穿越訊號只在「前一根 ≤ 上軌、這一根 > 上軌」時成立
        cs = flat12(40) + [breakout_bar(BAR_START + 40 * H12)]
        from strategies.v2x_ens import keltner_bands, stop_atr
        mid, upper = keltner_bands(cs, 15, 20, 2.0)
        ok, dist, reason = entry_signal(cs, mid, upper, stop_atr(cs, 14),
                                        {"stop_mult": 2.5})
        self.assertTrue(ok)
        self.assertGreater(dist, 0)
        self.assertEqual(reason, "穿越上軌")
        # 前一根已經在上軌之上（兩根都突破）→ 不是穿越，不成立
        cs2 = flat12(40) + [breakout_bar(BAR_START + 40 * H12),
                            breakout_bar(BAR_START + 41 * H12, close=106.0)]
        mid2, upper2 = keltner_bands(cs2, 15, 20, 2.0)
        ok2, _, _ = entry_signal(cs2, mid2, upper2, stop_atr(cs2, 14),
                                 {"stop_mult": 2.5})
        self.assertFalse(ok2)
        # 這一根沒站上上軌 → 不成立
        cs3 = flat12(41)
        mid3, upper3 = keltner_bands(cs3, 15, 20, 2.0)
        ok3, _, _ = entry_signal(cs3, mid3, upper3, stop_atr(cs3, 14),
                                 {"stop_mult": 2.5})
        self.assertFalse(ok3)


class TestFilters(unittest.TestCase):
    def test_btc_filter_blocks(self):
        # 測試 3a：大盤濾網關 → 不開新倉
        st = new_portfolio_account(vcfg(("ETH",)))
        by_coin = {"ETH@00": slice_bars(0)}
        run_bar(st, by_coin, filter_off_daily(), eth_daily=filter_on_daily())
        self.assertEqual(st["pending"], {})
        self.assertFalse(st["filter_on"])

    def test_funding_filter_blocks(self):
        # 測試 3b：資金費率 > 0.05% → 擋住；≤ 0.05% → 通過；抓不到 → 允許
        bar_close = BAR_START + 41 * H12
        self.assertTrue(funding_ok({}, bar_close))
        self.assertTrue(funding_ok({BAR_START + 40 * H12: 0.0004}, bar_close))
        self.assertFalse(funding_ok({BAR_START + 40 * H12: 0.0006}, bar_close))
        self.assertFalse(funding_ok({BAR_START + 40 * H12: 0.001}, bar_close))
        # 還沒結算的費率不算（不偷看未來）：只有收盤後才結算的 0.001，不擋
        self.assertTrue(funding_ok({bar_close + 8 * 3600000: 0.001}, bar_close))
        # 引擎層面：費率 0.001 時不掛進場單
        st = new_portfolio_account(vcfg(("ETH",)))
        eth, btc = eth_daily_rising()
        by_coin = {"ETH@00": slice_bars(0)}
        funding = {"ETH": {BAR_START + 40 * H12: 0.001}}
        run_bar(st, by_coin, btc, funding=funding, eth_daily=eth)
        self.assertEqual(st["pending"], {})

    def test_altseason_filter(self):
        # 測試 3c：山寨季濾網（只擋 BTC、ETH 以外的幣）
        eth_up, btc = eth_daily_rising()
        eth_down, _ = eth_daily_falling()
        self.assertTrue(altseason_ok(eth_up, btc))
        self.assertFalse(altseason_ok(eth_down, btc))
        self.assertFalse(altseason_ok(eth_up[:40], btc[:40]))  # 資料不足 → 關
        ctx_base = {"filter_on": True, "funding_map": {},
                    "bar_close_ts": BAR_START + 41 * H12,
                    "btc_daily": btc, "eth_daily": eth_up}
        self.assertTrue(entry_filters_ok("SOL", ctx_base))
        self.assertFalse(entry_filters_ok("SOL", dict(ctx_base, eth_daily=eth_down)))
        # BTC、ETH 不受山寨季限制
        self.assertTrue(entry_filters_ok("BTC", dict(ctx_base, eth_daily=eth_down)))
        self.assertTrue(entry_filters_ok("ETH", dict(ctx_base, eth_daily=eth_down)))
        # 大盤濾網關時，誰都進不去
        self.assertFalse(entry_filters_ok("BTC", dict(ctx_base, filter_on=False)))

    def test_no_lookahead_btc_filter(self):
        # 測試 3d：濾網只用已收盤的日 K——後面多一根高收盤的日線也不會影響當下的判斷
        st = new_portfolio_account(vcfg(("ETH",)))
        eth, btc = eth_daily_rising()
        # BTC 日線最後一根收盤 90（濾網關），但再補一根收盤 200 的「未來」日線：
        # 它的 ts 剛好是訊號 K 的收盤時間，引擎只看收盤時間 < 訊號 K 收盤的日線，所以濾網還是關
        btc_off = daily([100.0] * 169 + [90.0])
        future = daily([200.0], start=BAR_START + 41 * H12)
        by_coin = {"ETH@00": slice_bars(0)}
        run_bar(st, by_coin, btc_off + future, eth_daily=eth)
        self.assertFalse(st["filter_on"])
        self.assertEqual(st["pending"], {})


class TestThreeSlices(unittest.TestCase):
    def test_one_position_per_slice(self):
        # 測試 4：同一個幣在三種切法下可以各有一個子倉，但同一種切法不能有兩個
        st = new_portfolio_account(vcfg(("ETH",)))
        eth, btc = eth_daily_rising()
        series = {f"ETH@{sl}": slice_bars(off) for sl, off in SLICE_OFFSETS.items()}
        turnover = {"ETH": series["ETH@00"]}
        # 依時間順序逐根重播：00 切法突破根 → 04 → 08
        ts_list = sorted({c["ts"] for cs in series.values() for c in cs})
        for ts in ts_list[-3:]:  # 只重播最後三根（各切法的突破根）
            sub = {k: [c for c in cs if int(c["ts"]) <= ts] for k, cs in series.items()}
            run_bar(st, sub, btc, eth_daily=eth, turnover=turnover)
        self.assertEqual(sorted(st["pending"].keys()),
                         ["ETH@00", "ETH@04", "ETH@08"])
        # 補上各切法的下一根（執行根），三個子倉都開進去
        for sl, off in SLICE_OFFSETS.items():
            start = BAR_START + off * 3600000
            series[f"ETH@{sl}"] = series[f"ETH@{sl}"] + [
                c12(start + 41 * H12, 105.0, 106.0, 104.0, 106.0, 1000.0)]
        for ts in sorted({c["ts"] for cs in series.values() for c in cs if c["ts"] > ts_list[-3]}):
            sub = {k: [c for c in cs if int(c["ts"]) <= ts] for k, cs in series.items()}
            run_bar(st, sub, btc, eth_daily=eth, turnover=turnover)
        self.assertEqual(sorted(st["positions"].keys()),
                         ["ETH@00", "ETH@04", "ETH@08"])
        self.assertEqual(st["positions"]["ETH@04"]["slice"], "04")
        # 同一切法再出突破訊號：已經有倉位，不會再掛進場單
        series["ETH@00"] = series["ETH@00"] + [
            c12(BAR_START + 42 * H12, 106.0, 107.0, 105.0, 108.0, 1000.0)]
        run_bar(st, series, btc, eth_daily=eth, turnover=turnover)
        self.assertNotIn("ETH@00", st["pending"])


class TestExits(unittest.TestCase):
    def _opened_state(self, tp=None):
        st = new_portfolio_account(vcfg(("ETH",), tp=tp))
        eth, btc = eth_daily_rising()
        by_coin = {"ETH@00": slice_bars(0)}
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertIn("ETH@00", st["pending"])
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 41 * H12, 105.0, 106.0, 104.0, 106.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertIn("ETH@00", st["positions"])
        return st, by_coin, btc, eth

    def test_breakeven_moves_to_entry_x_10014(self):
        # 測試 5a：最高價碰到 +1R 後，停損移到進場價 × 1.0014
        st, by_coin, btc, eth = self._opened_state()
        pos = st["positions"]["ETH@00"]
        entry = pos["entry_price"]
        r = pos["r"]
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 42 * H12, 106.0, entry + r + 0.5, 105.5, 106.5, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertTrue(st["positions"]["ETH@00"]["breakeven_active"])
        self.assertAlmostEqual(st["positions"]["ETH@00"]["stop_price"],
                               entry * 1.0014, places=4)

    def test_mid_break_exits_next_open(self):
        # 測試 5b：收盤跌破中軌，下一根開盤出場，原因寫「跌破中軌」
        st, by_coin, btc, eth = self._opened_state()
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 42 * H12, 106.0, 106.5, 102.0, 99.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertEqual(st["pending"]["ETH@00"]["action"], "exit")
        self.assertEqual(st["pending"]["ETH@00"]["reason"], "跌破中軌")
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 43 * H12, 99.0, 99.5, 98.5, 99.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertNotIn("ETH@00", st["positions"])
        self.assertEqual(st["trades"][-1]["exit_reason"], "跌破中軌")

    def test_stop_checked_first_same_bar(self):
        # 測試 5c：同一根 K 同時碰到停損和跌破中軌，先算停損
        st, by_coin, btc, eth = self._opened_state()
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 42 * H12, 106.0, 106.5, 100.0, 99.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertNotIn("ETH@00", st["positions"])
        self.assertEqual(st["trades"][-1]["exit_reason"], "止損")
        self.assertNotIn("ETH@00", st["pending"])


class TestTimeStop(unittest.TestCase):
    def _run_bars(self, st, by_coin, btc, eth, bars):
        for i, (o, h, l, c) in enumerate(bars, start=42):
            by_coin["ETH@00"] = by_coin["ETH@00"] + [
                c12(BAR_START + i * H12, o, h, l, c, 1000.0)]
            run_bar(st, by_coin, btc, eth_daily=eth)

    def test_time_stop_after_10_bars(self):
        # 測試 6a：進場起 10 根內沒有任何收盤 ≥ 進場價 + 1R，在第 11 根開盤出場
        st, by_coin, btc, eth = TestExits()._opened_state()
        # 進場 105，1R 約 3.30 → 目標 108.3；之後 9 根收盤都在 106 上下，沒到過
        self._run_bars(st, by_coin, btc, eth,
                       [(106.0, 107.0, 105.5, 106.0)] * 9)
        self.assertEqual(st["pending"]["ETH@00"]["action"], "exit")
        self.assertEqual(st["pending"]["ETH@00"]["reason"], "時間停損")
        self.assertEqual(st["positions"]["ETH@00"]["bars_held"], 10)
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 51 * H12, 106.0, 106.5, 105.5, 106.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertNotIn("ETH@00", st["positions"])
        self.assertEqual(st["trades"][-1]["exit_reason"], "時間停損")
        self.assertEqual(st["trades"][-1]["exit_ts"], BAR_START + 51 * H12)

    def test_high_only_1r_still_time_stopped(self):
        # 測試 6b：只有最高價碰到 1R、收盤沒到，仍然會被時間停損
        st, by_coin, btc, eth = TestExits()._opened_state()
        bars = [(106.0, 109.0, 105.5, 106.0)]  # 第 1 根：最高價 109 碰到 1R，收盤 106 沒到
        bars += [(106.0, 107.0, 105.5, 106.0)] * 8
        self._run_bars(st, by_coin, btc, eth, bars)
        self.assertFalse(st["positions"]["ETH@00"]["saw_1r_close"])
        self.assertTrue(st["positions"]["ETH@00"]["breakeven_active"])  # 保本已啟動
        self.assertEqual(st["pending"]["ETH@00"]["reason"], "時間停損")

    def test_close_reaches_1r_no_time_stop(self):
        # 測試 6c：只要有一根收盤 ≥ 進場價 + 1R，就不會被時間停損
        st, by_coin, btc, eth = TestExits()._opened_state()
        bars = [(106.0, 107.0, 105.5, 106.0)] * 4
        bars += [(106.0, 109.5, 105.5, 109.0)]  # 第 5 根收盤 109 ≥ 108.3
        bars += [(109.0, 109.5, 108.5, 109.0)] * 4
        self._run_bars(st, by_coin, btc, eth, bars)
        self.assertTrue(st["positions"]["ETH@00"]["saw_1r_close"])
        self.assertEqual(st["pending"], {})
        self.assertIn("ETH@00", st["positions"])


class TestLeverageAndSizing(unittest.TestCase):
    def test_sizing_divides_by_three(self):
        # 測試 7a：部位大小 = 權益 × 0.5% ÷ 3 ÷ 停損距離（用含浮動盈虧的權益算）
        st = new_portfolio_account(vcfg(("ETH",)))
        eth, btc = eth_daily_rising()
        by_coin = {"ETH@00": slice_bars(0)}
        run_bar(st, by_coin, btc, eth_daily=eth)
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 41 * H12, 105.0, 106.0, 104.0, 106.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        pos = st["positions"]["ETH@00"]
        expected = (10000.0 * 0.005 / 3) / pos["r"]
        self.assertAlmostEqual(pos["qty"], expected, places=6)

    def test_leverage_cap_skips(self):
        # 測試 7b：槓桿超過 1.5 會整筆跳過，不會縮小部位
        st = new_portfolio_account(vcfg(("BTC", "ETH")))
        eth, btc = eth_daily_rising()
        # 先放一個很大的 BTC 持倉：進場 100、數量 150，開盤價 100 時名目 15000
        st["positions"]["BTC@00"] = {
            "coin": "BTC", "slice": "00", "direction": "long", "entry_price": 100.0,
            "entry_ts": BAR_START, "qty": 150.0, "notional": 15000.0,
            "initial_stop": 80.0, "stop_price": 80.0, "r": 20.0,
            "breakeven_active": False, "funding_total": 0.0,
            "entry_fee": 7.5, "entry_reason": "測試用持倉",
            "bars_held": 0, "saw_1r_close": False}
        by_coin = {
            "BTC@00": flat12(40, qv=1000.0) + [breakout_bar(BAR_START + 40 * H12, qv=1000.0)],
            "ETH@00": flat12(40, qv=500.0) + [breakout_bar(BAR_START + 40 * H12, qv=500.0)],
        }
        run_bar(st, by_coin, btc, eth_daily=eth,
                turnover={"BTC": by_coin["BTC@00"], "ETH": by_coin["ETH@00"]})
        self.assertIn("ETH@00", st["pending"])
        by_coin["BTC@00"] = by_coin["BTC@00"] + [
            c12(BAR_START + 41 * H12, 100.0, 100.5, 99.5, 100.0, 1000.0)]
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 41 * H12, 105.0, 106.0, 104.0, 106.0, 500.0)]
        run_bar(st, by_coin, btc, eth_daily=eth,
                turnover={"BTC": by_coin["BTC@00"], "ETH": by_coin["ETH@00"]})
        # (15000 + 約 530) / 10000 ≈ 1.55 > 1.5 → 整筆略過
        self.assertNotIn("ETH@00", st["positions"])
        self.assertNotIn("ETH@00", st["pending"])


class TestPartialTP(unittest.TestCase):
    def _opened_state(self, tp):
        st = new_portfolio_account(vcfg(("ETH",), tp=tp))
        eth, btc = eth_daily_rising()
        by_coin = {"ETH@00": slice_bars(0)}
        run_bar(st, by_coin, btc, eth_daily=eth)
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 41 * H12, 105.0, 106.0, 104.0, 106.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        return st, by_coin, btc, eth

    def test_partial_tp_once_then_remainder_continues(self):
        # 測試 8a：碰到 5R 平一半，只平一次，剩下一半照規則繼續
        st, by_coin, btc, eth = self._opened_state(tp=5)
        pos = st["positions"]["ETH@00"]
        entry, r, qty0 = pos["entry_price"], pos["r"], pos["qty"]
        tp_price = entry + 5 * r
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 42 * H12, 106.0, tp_price + 1.0, 105.0, tp_price - 1.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        partials = [t for t in st["trades"] if t["exit_reason"] == "半倉停利"]
        self.assertEqual(len(partials), 1)
        self.assertAlmostEqual(partials[0]["qty"], qty0 / 2, places=6)
        self.assertAlmostEqual(partials[0]["exit_price"], tp_price * 0.9999, places=2)
        self.assertTrue(partials[0]["partial_tp"])
        self.assertAlmostEqual(st["positions"]["ETH@00"]["qty"], qty0 / 2, places=6)
        self.assertTrue(st["positions"]["ETH@00"]["partial_tp_done"])
        # 再碰一次 5R：不會再平
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 43 * H12, tp_price, tp_price + 1.0, tp_price - 1.0, tp_price, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertEqual(len([t for t in st["trades"] if t["exit_reason"] == "半倉停利"]), 1)
        # 剩下一半收盤跌破中軌 → 正常出場（這根低點要高於保本止損，才不會先被保本止損）
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 44 * H12, 110.0, 110.5, 106.0, 99.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertEqual(st["pending"]["ETH@00"]["reason"], "跌破中軌")
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 45 * H12, 99.0, 99.5, 98.5, 99.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertNotIn("ETH@00", st["positions"])
        self.assertEqual(st["trades"][-1]["exit_reason"], "跌破中軌")
        self.assertAlmostEqual(st["trades"][-1]["qty"], qty0 / 2, places=6)

    def test_stop_beats_partial_tp_same_bar(self):
        # 測試 8b：同一根 K 同時碰到停損和 5R，先算停損（整筆停損，沒有半倉停利）
        st, by_coin, btc, eth = self._opened_state(tp=5)
        pos = st["positions"]["ETH@00"]
        tp_price = pos["entry_price"] + 5 * pos["r"]
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 42 * H12, 106.0, tp_price + 1.0, 100.0, 110.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertNotIn("ETH@00", st["positions"])
        self.assertEqual(len(st["trades"]), 1)
        self.assertEqual(st["trades"][0]["exit_reason"], "止損")
        self.assertFalse(any(t["exit_reason"] == "半倉停利" for t in st["trades"]))

    def test_v2x_never_partial_tp(self):
        # 測試 8c：V2X 帳戶（沒有半倉停利）碰到 5R 也不會平一半
        st, by_coin, btc, eth = self._opened_state(tp=None)
        pos = st["positions"]["ETH@00"]
        tp_price = pos["entry_price"] + 5 * pos["r"]
        by_coin["ETH@00"] = by_coin["ETH@00"] + [
            c12(BAR_START + 42 * H12, 106.0, tp_price + 1.0, 105.0, tp_price - 1.0, 1000.0)]
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertEqual(st["trades"], [])
        self.assertIn("ETH@00", st["positions"])
        self.assertNotIn("partial_tp_done", st["positions"]["ETH@00"])


class TestLatestPriceEquity(unittest.TestCase):
    """必修第 1 點：總權益／總名目要用每個持倉「當下最新價」，不是進場價。
    多切法時，某個切法的持倉在別的切法那根開盤時沒有自己的 K 線，舊寫法用進場價
    估算，浮動盈虧被當成 0，總權益和槓桿檢查都算錯。"""

    def _placed_state(self, qty=50.0):
        st = new_portfolio_account(vcfg(("ETH", "SOL")))
        st["equity"] = 10000.0
        st["positions"]["ETH@00"] = {
            "coin": "ETH", "slice": "00", "direction": "long", "entry_price": 100.0,
            "entry_ts": BAR_START, "qty": qty, "notional": round(qty * 100.0, 2),
            "initial_stop": 80.0, "stop_price": 80.0, "r": 20.0,
            "breakeven_active": False, "funding_total": 0.0,
            "entry_fee": 0.0, "entry_reason": "測試用持倉",
            "bars_held": 0, "saw_1r_close": False}
        return st

    def test_other_slice_open_is_latest_price(self):
        # ETH@00 以 100 進場、數量 50，現在價格 150：在 04 切法那根開盤時，
        # @00 子倉沒有自己的 K 線，但 @04 那根開盤 150 就是那一小時 1H K 的開盤價，
        # 權益 = 10000 + 50×(150−100) = 12500，現有名目 = 50×150 = 7500。
        # （自己切法最近一根收盤是 140：要證明用的是 @04 開盤價 150，不是 140）
        st = self._placed_state()
        exec_ts = BAR_START + 4 * 3600000 + 40 * H12
        bar_by_coin = {"ETH@04": c12(exec_ts, 150.0, 151.0, 149.0, 150.5, 1000.0)}
        hist = {"ETH@00": flat12(40) + [c12(BAR_START + 40 * H12, 139.0, 141.0, 138.0, 140.0, 1000.0)]}
        self.assertAlmostEqual(_total_equity_at_open(st, bar_by_coin, hist), 12500.0)
        self.assertAlmostEqual(_total_notional_at_open(st, bar_by_coin, hist), 7500.0)

    def test_fallback_to_last_closed_close(self):
        # 沒有其他切法在這根開盤的 K 線時，退回自己最近一根已收盤 K 線的收盤價 140：
        # 權益 = 10000 + 50×(140−100) = 12000，名目 = 50×140 = 7000。
        st = self._placed_state()
        hist = {"ETH@00": flat12(40) + [c12(BAR_START + 40 * H12, 139.0, 141.0, 138.0, 140.0, 1000.0)]}
        self.assertAlmostEqual(_total_equity_at_open(st, {}, hist), 12000.0)
        self.assertAlmostEqual(_total_notional_at_open(st, {}, hist), 7000.0)
        # 完全沒 K 線資料時才用進場價（浮動損益 0）：權益 10000、名目 5000
        self.assertAlmostEqual(_total_equity_at_open(st, {}, {}), 10000.0)
        self.assertAlmostEqual(_total_notional_at_open(st, {}, {}), 5000.0)

    def test_sizing_uses_total_equity_with_floating_pnl(self):
        # 走完整引擎：在 04 切法那根開盤，SOL@04 的進場單成交，數量要用含浮動盈虧的
        # 權益 12500 算：(12500 × 0.5% ÷ 3) ÷ 停損距離 10 = 2.0833。
        # （舊寫法用進場價、浮動當 0，會算成 (10000 × 0.5% ÷ 3) ÷ 10 = 1.6667）
        st = self._placed_state()
        exec_ts = BAR_START + 4 * 3600000 + 40 * H12
        st["last_processed_ts"] = BAR_START + 40 * H12
        st["pending"] = {"SOL@04": {"action": "entry", "stop_distance": 10.0, "reason": "測試"}}
        eth, btc = eth_daily_rising()
        by_coin = {
            "ETH@00": flat12(40) + [c12(BAR_START + 40 * H12, 139.0, 141.0, 138.0, 140.0, 1000.0)],
            "ETH@04": [c12(BAR_START + 4 * 3600000 + i * H12, 150.0, 151.0, 149.0, 150.0, 1000.0)
                       for i in range(41)],
            "SOL@04": [c12(exec_ts, 150.0, 151.0, 149.0, 150.5, 1000.0)],
        }
        run_bar(st, by_coin, btc, eth_daily=eth)
        pos = st["positions"].get("SOL@04")
        self.assertIsNotNone(pos)
        self.assertAlmostEqual(pos["qty"], (12500.0 * 0.005 / 3) / 10.0, places=6)

    def test_leverage_check_uses_latest_price(self):
        # ETH@00 進場 100、數量 130，現在價格跌到 60：正確權益 = 10000 + 130×(60−100)
        # = 4800，現有名目 = 130×60 = 7800，已經 1.625 倍，新倉不管多小都該整筆跳過。
        # （舊寫法用進場價：權益 10000、名目 13000，1.3 倍，會錯誤地開進去。）
        st = self._placed_state(qty=130.0)
        exec_ts = BAR_START + 4 * 3600000 + 40 * H12
        st["last_processed_ts"] = BAR_START + 40 * H12
        st["pending"] = {"SOL@04": {"action": "entry", "stop_distance": 10.0, "reason": "測試"}}
        eth, btc = eth_daily_rising()
        by_coin = {
            "ETH@00": flat12(40) + [c12(BAR_START + 40 * H12, 99.0, 100.0, 98.0, 99.0, 1000.0)],
            "ETH@04": [c12(BAR_START + 4 * 3600000 + i * H12, 60.0, 61.0, 59.0, 60.0, 1000.0)
                       for i in range(41)],
            "SOL@04": [c12(exec_ts, 150.0, 151.0, 149.0, 150.5, 1000.0)],
        }
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertNotIn("SOL@04", st["positions"])
        self.assertNotIn("SOL@04", st["pending"])
        self.assertIn("ETH@00", st["positions"])


class TestNoLookaheadCatchUp(unittest.TestCase):
    """順便修：一次補跑好幾根 K 線時，日線濾網和成交額排名都只能用當根收盤前已收盤的資料。"""

    def test_catchup_daily_filter_ignores_unclosed_day(self):
        # BTC 日線最後一根已收盤收 90（濾網關），再加一根在訊號 K 收盤那天才開盤、
        # 還沒收盤的日 K（收盤 200）：舊寫法會把它當已收盤，濾網被它打開；
        # 正確寫法要排除它，濾網維持關，ETH 的進場單也不會掛。
        # 收尾的山寨季顯示也一樣：ETH 未來日 K（收盤 1.0）配 BTC 未來日 K（收盤 200）
        # 會把比值壓到 0.005，舊寫法山寨季關；正確寫法兩根都排除，山寨季開。
        st = new_portfolio_account(vcfg(("ETH",)))
        eth, _btc = eth_daily_rising()
        eth = eth + [c12(BAR_START + 20 * DAY, 1.0, 1.5, 0.5, 1.0, 1000.0)]
        btc = filter_off_daily()
        btc = btc + [c12(BAR_START + 20 * DAY, 200.0, 200.5, 199.5, 200.0, 1000.0)]
        by_coin = {"ETH@00": slice_bars(0)}
        # 一次補跑兩根（39、40 號）：先設 last_processed_ts，再一次傳入整段序列
        st["last_processed_ts"] = BAR_START + 38 * H12
        run_bar(st, by_coin, btc, eth_daily=eth)
        self.assertFalse(st["filter_on"])
        self.assertEqual(st["pending"], {})
        self.assertTrue(st.get("altseason_on"))

    def test_catchup_turnover_ignores_future_bars(self):
        # BTC、ETH 都在同一根出突破訊號，前 30 名只取 1 名：過去 30 天成交額 ETH 大、
        # BTC 小，ETH 該是第 1 名。排名用的 K 線另外多給 60 根「未來」K 線（BTC 成交額暴增），
        # 舊寫法會讓 BTC 衝到第 1 名；正確寫法截到訊號根為止，ETH 才是第 1 名。
        st = new_portfolio_account(vcfg(("BTC", "ETH"), universe_top_n=1))
        eth, btc = eth_daily_rising()
        by_coin = {
            "BTC@00": flat12(40, qv=100.0) + [breakout_bar(BAR_START + 40 * H12, qv=100.0)],
            "ETH@00": flat12(40, qv=1000.0) + [breakout_bar(BAR_START + 40 * H12, qv=1000.0)],
        }
        future = [c12(BAR_START + 41 * H12 + i * H12, 100.0, 100.5, 99.5, 100.0, 100000.0)
                  for i in range(60)]
        turnover = {"BTC": by_coin["BTC@00"] + future, "ETH": by_coin["ETH@00"]}
        st["last_processed_ts"] = BAR_START + 38 * H12
        run_bar(st, by_coin, btc, eth_daily=eth, turnover=turnover)
        self.assertEqual(st["top30"], ["ETH"])
        self.assertEqual(list(st["pending"].keys()), ["ETH@00"])


if __name__ == "__main__":
    unittest.main()

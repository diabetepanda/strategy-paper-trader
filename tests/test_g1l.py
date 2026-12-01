# -*- coding: utf-8 -*-
"""G1L 12H Keltner 多頭組合測試。12H K 線用自製 helper（ts 從 2026-06-10 UTC 起，
BTC 日線從 2026-01-01 起共 170 根，濾網 EMA150 才有足夠暖機）。"""
import unittest

from indicators import ema_series, atr_series, synthesize_12h_utc
from okx import parse_candles
from portfolio import (new_portfolio_account, process_new_bars,
                       calc_portfolio_stats, calc_total_leverage)
from strategies.g1l_keltner import (keltner_bands, stop_atr, btc_filter_ok,
                                    turnover_rank, position_qty, COINS,
                                    RULES_ZH, STRATEGY_NAME)

DAY = 86400000
H12 = 43200000
BASE_TS = 1767225600000  # 2026-01-01 00:00 UTC
BAR_START = BASE_TS + 160 * DAY  # 2026-06-10 00:00 UTC，12H 序列從這裡起


def c12(ts, o, h, l, c, qv=1000.0):
    return {"ts": int(ts), "open": float(o), "high": float(h), "low": float(l),
            "close": float(c), "volume": 1.0, "quote_volume": float(qv), "confirm": "1"}


def flat12(n, qv=1000.0, start=BAR_START, price=100.0):
    return [c12(start + i * H12, price, price + 0.5, price - 0.5, price, qv)
            for i in range(n)]


def breakout_bar(ts, close=105.0, qv=1000.0, open_=100.0):
    return c12(ts, open_, close + 0.5, close - 0.5, close, qv)


def daily(closes, start=BASE_TS):
    out = []
    for i, cl in enumerate(closes):
        out.append(c12(start + i * DAY, cl, cl + 0.5, cl - 0.5, cl, 1000.0))
    return out


def filter_on_daily():
    return daily([100.0] * 169 + [110.0])


def filter_off_daily():
    return daily([100.0] * 169 + [90.0])


def cfg(coins=("BTC", "ETH"), **over):
    params = {"ema_period": 15, "atr_period": 20, "atr_stop_period": 14,
              "channel_mult": 2.5, "stop_mult": 2.5, "risk_pct": 0.005,
              "max_leverage": 1.5, "universe_top_n": 30, "turnover_days": 30}
    params.update(over)
    return {"id": "g1l-12h", "kind": "portfolio", "strategy": "g1l_keltner",
            "symbol": "多幣組合", "timeframe": "12H", "coins": list(coins),
            "params": params}


class TestG1LIndicators(unittest.TestCase):
    def test_bands_correct(self):
        cs = flat12(40) + [breakout_bar(BAR_START + 40 * H12)]
        mid, upper = keltner_bands(cs)
        ema = ema_series(cs, 15)
        atr = atr_series(cs, 20)
        self.assertAlmostEqual(mid, ema[-1], places=6)
        self.assertAlmostEqual(upper, ema[-1] + 2.5 * atr[-1], places=6)
        self.assertGreater(cs[-1]["close"], upper)  # 這根收盤確實突破上軌
        self.assertIsNotNone(stop_atr(cs, 14))
        self.assertGreater(stop_atr(cs, 14), 0)

    def test_bands_warmup_insufficient(self):
        self.assertEqual(keltner_bands(flat12(10)), (None, None))
        self.assertIsNone(stop_atr(flat12(10), 14))

    def test_btc_filter(self):
        self.assertTrue(btc_filter_ok(filter_on_daily()))
        self.assertFalse(btc_filter_ok(filter_off_daily()))
        self.assertFalse(btc_filter_ok(daily([100.0] * 100)))  # 日線不足 151 根 → 關

    def test_turnover_rank(self):
        by_coin = {"A": flat12(60, qv=100.0), "B": flat12(60, qv=500.0),
                   "C": flat12(60, qv=300.0)}
        top, turn = turnover_rank(by_coin, 30, 2)
        self.assertEqual(top, ["B", "C"])
        self.assertAlmostEqual(turn["B"], 500.0 * 60)

    def test_position_qty(self):
        # 權益 10000、風險 0.5% = 50，止損距離 2.5 → 數量 20
        self.assertAlmostEqual(position_qty(10000, 2.5, 0.005), 20.0)
        self.assertEqual(position_qty(10000, 0), 0.0)
        self.assertEqual(position_qty(0, 2.5), 0.0)

    def test_quote_volume_parsed(self):
        row = ["1767225600000", "100", "101", "99", "100", "1.5", "2.5", "123.45", "1"]
        parsed = parse_candles([row])
        self.assertAlmostEqual(parsed[0]["quote_volume"], 123.45)

    def test_meta(self):
        self.assertEqual(len(COINS), 40)
        self.assertEqual(len(set(COINS)), 40)
        self.assertIn("多頭組合", STRATEGY_NAME)
        self.assertIn("前 30 名", RULES_ZH)


class TestSynthesize12H(unittest.TestCase):
    def _h1(self, start_ts, n, price=100.0, qv=10.0):
        # 1H K 線：每根收盤價遞增 0.1，方便驗證收盤取最後一根
        out = []
        for i in range(n):
            c = price + i * 0.1
            out.append(c12(start_ts + i * 3600000, c, c + 0.5, c - 0.5, c, qv))
        return out

    def test_utc_aligned_buckets(self):
        # 從 UTC 2026-01-01 00:00 起 36 根 1H：應合成 3 根 UTC 12H（00:00 / 12:00 / 次日 00:00）
        cs = self._h1(BASE_TS, 36)
        out = synthesize_12h_utc(cs)
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0]["ts"], BASE_TS)
        self.assertEqual(out[1]["ts"], BASE_TS + 12 * 3600000)
        self.assertEqual(out[2]["ts"], BASE_TS + 24 * 3600000)
        # 第一根 12H：開=第一根 1H 開、高=最高、低=最低、收=第 12 根收、成交額=12 根加總
        self.assertAlmostEqual(out[0]["open"], 100.0)
        self.assertAlmostEqual(out[0]["close"], 100.0 + 11 * 0.1)
        self.assertAlmostEqual(out[0]["quote_volume"], 120.0)
        self.assertEqual(out[0]["count"], 12)

    def test_okx_native_12h_offset_is_not_utc(self):
        # OKX 原生 12H 開在 UTC 04:00 / 16:00（UTC+8 的 12:00 / 00:00）。
        # 從 UTC 04:00 起的 1H 序列，UTC 12H 桶子第一個是「04:00–12:00」只有 8 根（不完整，丟掉），
        # 第一個完整的是 12:00–24:00。
        cs = self._h1(BASE_TS + 4 * 3600000, 24)
        out = synthesize_12h_utc(cs)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["ts"], BASE_TS + 12 * 3600000)

    def test_incomplete_bucket_dropped(self):
        # 只有 20 根 1H：第一個半天滿 12 根，第二個半天只有 8 根 → 只合成 1 根
        out = synthesize_12h_utc(self._h1(BASE_TS, 20))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["ts"], BASE_TS)

    def test_empty(self):
        self.assertEqual(synthesize_12h_utc([]), [])


class TestG1LPortfolio(unittest.TestCase):
    def _signal_state(self, coins=("ETH",), daily_candles=None, **over):
        """回傳 (state, candles_by_coin)：已處理到突破訊號那根，pending 已掛好。"""
        st = new_portfolio_account(cfg(coins, **over))
        by_coin = {}
        for coin in coins:
            by_coin[coin] = flat12(40, qv=1000.0) + [breakout_bar(BAR_START + 40 * H12)]
        process_new_bars(st, by_coin, daily_candles or filter_on_daily())
        return st, by_coin

    def _next_bar(self, by_coin, ts, close=106.0, open_=105.0, qv=1000.0):
        for coin in by_coin:
            by_coin[coin] = by_coin[coin] + [c12(ts, open_, close + 0.5, close - 0.5, close, qv)]
        return by_coin

    def test_filter_off_no_entry(self):
        st, by_coin = self._signal_state(daily_candles=filter_off_daily())
        self.assertFalse(st["filter_on"])
        self.assertEqual(st["pending"], {})
        self._next_bar(by_coin, BAR_START + 41 * H12)
        process_new_bars(st, by_coin, filter_off_daily())
        self.assertEqual(st["positions"], {})

    def test_entry_at_next_open(self):
        st, by_coin = self._signal_state()
        self.assertTrue(st["filter_on"])
        self.assertIn("ETH", st["pending"])
        self.assertEqual(st["pending"]["ETH"]["action"], "entry")
        self._next_bar(by_coin, BAR_START + 41 * H12)
        process_new_bars(st, by_coin, filter_on_daily())
        pos = st["positions"].get("ETH")
        self.assertIsNotNone(pos)
        self.assertAlmostEqual(pos["entry_price"], 105.0 * 1.0001, places=4)
        self.assertGreater(pos["qty"], 0)
        self.assertEqual(pos["direction"], "long")
        self.assertEqual(st["pending"], {})

    def test_leverage_cap_skips(self):
        st, by_coin = self._signal_state(coins=("BTC", "ETH"))
        # 手動放一個很大的 BTC 持倉：名目 14000，權益 10000，已佔 1.4 倍
        st["positions"]["BTC"] = {
            "coin": "BTC", "direction": "long", "entry_price": 100.0,
            "entry_ts": BAR_START, "qty": 140.0, "notional": 14000.0,
            "initial_stop": 97.0, "stop_price": 97.0, "r": 3.0,
            "breakeven_active": False, "funding_total": 0.0,
            "entry_fee": 7.0, "entry_reason": "測試用持倉"}
        self._next_bar(by_coin, BAR_START + 41 * H12)
        process_new_bars(st, by_coin, filter_on_daily())
        # ETH 這筆加進去會超過 1.5 倍，整筆略過；BTC 持倉不受影響
        self.assertNotIn("ETH", st["positions"])
        self.assertIn("BTC", st["positions"])
        self.assertEqual(len(st["trades"]), 0)

    def test_gap_stop_uses_open(self):
        st, by_coin = self._signal_state()
        self._next_bar(by_coin, BAR_START + 41 * H12)
        process_new_bars(st, by_coin, filter_on_daily())
        pos = st["positions"]["ETH"]
        stop = pos["stop_price"]
        # 下一根開盤 100，已經跳空穿過止損（約 101.7），低點 99
        by_coin["ETH"] = by_coin["ETH"] + [c12(BAR_START + 42 * H12, 100.0, 101.0, 99.0, 100.5)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertNotIn("ETH", st["positions"])
        self.assertEqual(len(st["trades"]), 1)
        tr = st["trades"][0]
        self.assertEqual(tr["exit_reason"], "止損")
        # 用開盤價成交（再扣賣出滑價 1bp），不是用止損價
        self.assertAlmostEqual(tr["exit_price"], 100.0 * 0.9999, places=4)
        self.assertLess(tr["exit_price"], stop)

    def test_breakeven_after_1r(self):
        st, by_coin = self._signal_state()
        self._next_bar(by_coin, BAR_START + 41 * H12)
        process_new_bars(st, by_coin, filter_on_daily())
        pos = st["positions"]["ETH"]
        entry, r = pos["entry_price"], pos["r"]
        # 這根最高衝過 entry + 1R：只移止損到保本 +0.14%，不平倉
        by_coin["ETH"] = by_coin["ETH"] + [c12(BAR_START + 42 * H12, 106.0, entry + r + 1.0, 105.0, 107.0)]
        process_new_bars(st, by_coin, filter_on_daily())
        pos = st["positions"]["ETH"]
        self.assertTrue(pos["breakeven_active"])
        self.assertAlmostEqual(pos["stop_price"], entry * 1.0014, places=4)
        # 下一根低點跌破保本止損 → 保本止損出場
        by_coin["ETH"] = by_coin["ETH"] + [c12(BAR_START + 43 * H12, 107.0, 107.5, entry * 1.0014 - 1.0, 106.0)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertNotIn("ETH", st["positions"])
        self.assertEqual(st["trades"][0]["exit_reason"], "保本止損")

    def test_exit_below_mid(self):
        st = new_portfolio_account(cfg(("ETH",)))
        # 直接放一個持倉：進場 100、止損 90（遠低於中軌）、r=10
        st["positions"]["ETH"] = {
            "coin": "ETH", "direction": "long", "entry_price": 100.0,
            "entry_ts": BAR_START, "qty": 5.0, "notional": 500.0,
            "initial_stop": 90.0, "stop_price": 90.0, "r": 10.0,
            "breakeven_active": False, "funding_total": 0.0,
            "entry_fee": 0.25, "entry_reason": "測試用持倉"}
        st["last_processed_ts"] = BAR_START + 40 * H12
        # 這根收盤 99 跌破中軌（約 100），低點 95 沒碰到止損 90 → 待出場
        by_coin = {"ETH": flat12(41) + [c12(BAR_START + 41 * H12, 100.0, 101.0, 95.0, 99.0)]}
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertEqual(st["pending"]["ETH"]["action"], "exit")
        # 下一根開盤出場
        by_coin["ETH"] = by_coin["ETH"] + [c12(BAR_START + 42 * H12, 99.0, 99.5, 98.0, 98.5)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertNotIn("ETH", st["positions"])
        self.assertEqual(st["trades"][0]["exit_reason"], "訊號出場")

    def test_multi_signal_turnover_order(self):
        # BTC 成交額大、ETH 小；槓桿上限調到 0.25 倍，只容得下第一筆
        st = new_portfolio_account(cfg(("BTC", "ETH"), max_leverage=0.25))
        by_coin = {
            "BTC": flat12(40, qv=1000.0) + [breakout_bar(BAR_START + 40 * H12, qv=1000.0)],
            "ETH": flat12(40, qv=500.0) + [breakout_bar(BAR_START + 40 * H12, qv=500.0)],
        }
        process_new_bars(st, by_coin, filter_on_daily())
        # 兩個都掛 pending，而且 BTC（成交額大）排在前面
        self.assertEqual(list(st["pending"].keys()), ["BTC", "ETH"])
        self._next_bar(by_coin, BAR_START + 41 * H12)
        process_new_bars(st, by_coin, filter_on_daily())
        # 只有成交額大的 BTC 開到倉，ETH 因槓桿上限被整筆略過
        self.assertIn("BTC", st["positions"])
        self.assertNotIn("ETH", st["positions"])

    def test_top30_gate(self):
        # 前 30 名只取 1 名：BTC 成交額大進得去，ETH 訊號再好也進不去
        st = new_portfolio_account(cfg(("BTC", "ETH"), universe_top_n=1))
        by_coin = {
            "BTC": flat12(40, qv=1000.0) + [breakout_bar(BAR_START + 40 * H12, qv=1000.0)],
            "ETH": flat12(40, qv=500.0) + [breakout_bar(BAR_START + 40 * H12, qv=500.0)],
        }
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertEqual(st["top30"], ["BTC"])
        self.assertEqual(list(st["pending"].keys()), ["BTC"])
        self._next_bar(by_coin, BAR_START + 41 * H12)
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertIn("BTC", st["positions"])
        self.assertNotIn("ETH", st["positions"])

    def test_holding_outside_top30_not_closed(self):
        st = new_portfolio_account(cfg(("BTC", "ETH"), universe_top_n=1))
        by_coin = {
            "BTC": flat12(40, qv=100.0) + [breakout_bar(BAR_START + 40 * H12, qv=100.0)],
            "ETH": flat12(40, qv=1000.0) + [breakout_bar(BAR_START + 40 * H12, qv=1000.0)],
        }
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertEqual(st["top30"], ["ETH"])
        self.assertEqual(list(st["pending"].keys()), ["ETH"])
        # 執行根：ETH 開倉；BTC 成交額突然變超大，下一輪 ETH 會掉出前 30 名
        for coin in by_coin:
            qv = 100000.0 if coin == "BTC" else 0.0
            by_coin[coin] = by_coin[coin] + [c12(BAR_START + 41 * H12, 105.0, 106.5, 104.0, 106.0, qv)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertIn("ETH", st["positions"])
        self.assertEqual(st["top30"], ["BTC"])  # ETH 已掉出前 30 名
        # 再一根：ETH 收盤仍在中軌之上、沒碰止損 → 繼續持有，不被強制平倉
        for coin in by_coin:
            qv = 100000.0 if coin == "BTC" else 0.0
            by_coin[coin] = by_coin[coin] + [c12(BAR_START + 42 * H12, 106.0, 107.0, 105.0, 106.5, qv)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertIn("ETH", st["positions"])
        self.assertEqual(len(st["trades"]), 0)

    def test_stop_then_no_immediate_reentry(self):
        # 第 1 點回歸測試：開多後，下一根低點打到停損、但收盤又站回上軌。
        # 舊寫法會平倉後立刻又掛一筆進場單；正確是這根完全跳過，pending 裡沒有該幣。
        st, by_coin = self._signal_state()
        self._next_bar(by_coin, BAR_START + 41 * H12)  # 執行根：開盤 105 做多
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertIn("ETH", st["positions"])
        stop = st["positions"]["ETH"]["stop_price"]
        # 這根：低點 100 打到停損（約 101.7），收盤 108 又站回上軌之上
        by_coin["ETH"] = by_coin["ETH"] + [c12(BAR_START + 42 * H12, 105.0, 108.5, 100.0, 108.0)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertNotIn("ETH", st["positions"])
        self.assertEqual(len(st["trades"]), 1)
        self.assertEqual(st["trades"][0]["exit_reason"], "止損")
        self.assertLess(st["trades"][0]["exit_price"], stop)
        self.assertNotIn("ETH", st["pending"])  # 關鍵：同根不立刻重掛進場單
        # 下一根起可以再依規則判斷：收盤仍在上軌之上 → 重新掛進場單
        by_coin["ETH"] = by_coin["ETH"] + [c12(BAR_START + 43 * H12, 108.0, 109.0, 107.0, 109.0)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertIn("ETH", st["pending"])
        self.assertEqual(st["pending"]["ETH"]["action"], "entry")

    def test_leverage_uses_total_equity(self):
        # 第 6 點：槓桿上限的分母是「已實現權益 + 以開盤價計的浮動損益」（跟網站顯示同一套），
        # 倉位大小仍只用已實現權益的 0.5% 算。
        # 現有 BTC 持倉：進場 100、數量 140、止損 80（夠遠，不會被測試的 K 線打到）。
        def setup(btc_open):
            st = new_portfolio_account(cfg(("BTC", "ETH")))
            st["positions"]["BTC"] = {
                "coin": "BTC", "direction": "long", "entry_price": 100.0,
                "entry_ts": BAR_START, "qty": 140.0, "notional": 14000.0,
                "initial_stop": 80.0, "stop_price": 80.0, "r": 20.0,
                "breakeven_active": False, "funding_total": 0.0,
                "entry_fee": 7.0, "entry_reason": "測試用持倉"}
            by_coin = {
                "BTC": flat12(40, qv=1000.0) + [breakout_bar(BAR_START + 40 * H12, qv=1000.0)],
                "ETH": flat12(40, qv=500.0) + [breakout_bar(BAR_START + 40 * H12, qv=500.0)],
            }
            process_new_bars(st, by_coin, filter_on_daily())
            self.assertEqual(list(st["pending"].keys()), ["ETH"])
            # 執行根：ETH 開盤 100 做多；BTC 開盤價決定浮動損益
            by_coin["BTC"] = by_coin["BTC"] + [c12(BAR_START + 41 * H12, btc_open, btc_open + 1, btc_open - 1, btc_open, 1000.0)]
            by_coin["ETH"] = by_coin["ETH"] + [c12(BAR_START + 41 * H12, 100.0, 101.0, 99.5, 101.0, 500.0)]
            process_new_bars(st, by_coin, filter_on_daily())
            return st
        # (a) BTC 浮盈：開盤 110，總權益 10000+1400=11400，
        # (15400+1514)/11400 ≈ 1.48 ≤ 1.5 → 開得進去（只用已實現權益算會是 1.69，舊寫法會略過）
        st_a = setup(110.0)
        self.assertIn("ETH", st_a["positions"])
        # (b) BTC 浮虧：開盤 90，總權益 10000-1400=8600，
        # (12600+1514)/8600 ≈ 1.64 > 1.5 → 整筆略過（只用已實現權益算會是 1.41，舊寫法會開進去）
        st_b = setup(90.0)
        self.assertNotIn("ETH", st_b["positions"])
        self.assertIn("BTC", st_b["positions"])

    def test_pending_carried_when_bar_missing(self):
        # 第 7 點：待成交單在「這根沒有該幣 K 線」時留到下一根再試，不直接作廢。
        st = new_portfolio_account(cfg(("BTC", "ETH")))
        by_coin = {
            "BTC": flat12(40, qv=100.0),
            "ETH": flat12(40, qv=1000.0) + [breakout_bar(BAR_START + 40 * H12, qv=1000.0)],
        }
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertEqual(list(st["pending"].keys()), ["ETH"])
        # 下一根只有 BTC 有 K 線，ETH 缺根：ETH 的進場單要留著，不能作廢
        by_coin["BTC"] = by_coin["BTC"] + [c12(BAR_START + 41 * H12, 100.0, 100.5, 99.5, 100.0, 100.0)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertIn("ETH", st["pending"])
        self.assertEqual(st["pending"]["ETH"]["action"], "entry")
        self.assertNotIn("ETH", st["positions"])
        # 再下一根 ETH 的 K 線回來了：開盤成交
        by_coin["ETH"] = by_coin["ETH"] + [c12(BAR_START + 42 * H12, 105.0, 106.0, 104.0, 106.0, 1000.0)]
        by_coin["BTC"] = by_coin["BTC"] + [c12(BAR_START + 42 * H12, 100.0, 100.5, 99.5, 100.0, 100.0)]
        process_new_bars(st, by_coin, filter_on_daily())
        self.assertIn("ETH", st["positions"])
        self.assertEqual(st["pending"], {})

    def test_stats_and_leverage(self):
        st, by_coin = self._signal_state()
        self._next_bar(by_coin, BAR_START + 41 * H12)
        process_new_bars(st, by_coin, filter_on_daily())
        stats = calc_portfolio_stats(st, {"ETH": 110.0})
        self.assertGreater(stats["equity"], 10000)  # 浮盈（進場 105 → 標記 110）
        self.assertGreater(stats["total_leverage"], 0)
        self.assertLess(stats["total_leverage"], 1.5)
        self.assertEqual(stats["positions_count"], 1)
        self.assertEqual(calc_total_leverage(new_portfolio_account(cfg(())), {}), 0.0)


class TestRunHelpers(unittest.TestCase):
    def test_merge_latest(self):
        # 第 2 點：補最新一頁的純邏輯——去重、依時間排序、不改原本的 list
        from run import merge_latest, WARMUP_BTC_DAILY
        a = [c12(BASE_TS, 100, 101, 99, 100), c12(BASE_TS + 3600000, 100, 101, 99, 100)]
        b = [c12(BASE_TS + 3600000, 100, 101, 99, 100), c12(BASE_TS + 7200000, 100, 101, 99, 100)]
        out = merge_latest(a, b)
        self.assertEqual([c["ts"] for c in out],
                         [BASE_TS, BASE_TS + 3600000, BASE_TS + 7200000])
        self.assertEqual(len(a), 2)  # 原本的不被改到
        # 最新一頁完全是舊資料時，原樣回傳
        self.assertEqual([c["ts"] for c in merge_latest(a, a)], [c["ts"] for c in a])
        # 空的也不會壞
        self.assertEqual(merge_latest([], b), b)

    def test_btc_daily_warmup_at_least_600(self):
        # 第 2 點：BTC 日線暖機至少 600 根（EMA150 種子誤差才夠小）
        from run import WARMUP_BTC_DAILY
        self.assertGreaterEqual(WARMUP_BTC_DAILY, 600)


class TestG1LGoldenRegression(unittest.TestCase):
    def _assert_close(self, actual, expected, path=""):
        # 遞迴比對：dict/list 結構要完全一樣，浮點數允許 1e-6 誤差
        if isinstance(expected, dict):
            self.assertIsInstance(actual, dict, path)
            self.assertEqual(set(actual.keys()), set(expected.keys()), path)
            for k in expected:
                self._assert_close(actual[k], expected[k], f"{path}.{k}")
        elif isinstance(expected, list):
            self.assertIsInstance(actual, list, path)
            self.assertEqual(len(actual), len(expected), path)
            for i, (a, e) in enumerate(zip(actual, expected)):
                self._assert_close(a, e, f"{path}[{i}]")
        elif isinstance(expected, float):
            self.assertAlmostEqual(actual, expected, places=6, msg=path)
        else:
            self.assertEqual(actual, expected, path)

    def test_engine_matches_pre_refactor(self):
        # 第 9 點：引擎改成可設定參數的版本後，G1L 用同一份歷史跑出來的結果要和改之前完全一樣。
        # 對照值是 2026-12-01 改版前用舊引擎跑同一份輸入產生的（tests/fixtures/g1l_golden.json），
        # 內容包括一次停損、一次跳空止損、一次保本止損、資金費、停損後不立刻重掛。
        import json
        import os
        path = os.path.join(os.path.dirname(__file__), "fixtures", "g1l_golden.json")
        with open(path, encoding="utf-8") as f:
            fx = json.load(f)
        st = new_portfolio_account(cfg(tuple(fx["cfg_coins"])))
        inp = fx["input"]
        by_coin = inp["candles_by_coin"]
        for ts in fx["replay_ts"]:
            sub = {coin: [c for c in cs if int(c["ts"]) <= ts]
                   for coin, cs in by_coin.items()}
            process_new_bars(st, sub, inp["btc_daily"], inp["funding_maps"])
        exp = fx["expected"]
        for key in ["equity", "positions", "trades", "equity_curve", "pending",
                    "top30", "filter_on", "last_processed_ts", "peak_equity",
                    "max_drawdown_pct"]:
            self._assert_close(st[key], exp[key], key)


if __name__ == "__main__":
    unittest.main()

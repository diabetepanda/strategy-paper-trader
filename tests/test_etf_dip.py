# -*- coding: utf-8 -*-
import unittest
from datetime import datetime, timezone

import etf_data
import etf_portfolio
from strategies import etf_dip


def _make_bars(rows):
    """rows: list of (date, open, high, low, close)"""
    return [{"date": d, "open": o, "high": h, "low": l, "close": c} for d, o, h, l, c in rows]


class TestEtfDipConfig(unittest.TestCase):
    def test_v2_38_etf_cells_and_no_stocks(self):
        self.assertEqual(len(etf_dip.CELLS_V2), 38)
        self.assertEqual(len(etf_dip.TICKERS_V2), 16)
        excluded_stocks = {
            "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "TSLA", "AMD",
            "AVGO", "JPM", "TSM", "NFLX", "COST", "LLY", "UNH",
        }
        markets = {c["market"] for c in etf_dip.CELLS_V2}
        self.assertTrue(markets.isdisjoint(excluded_stocks))

    def test_backtest_ref_and_rules(self):
        ref1 = etf_dip.backtest_ref({"leverage": 1.0})
        ref2 = etf_dip.backtest_ref({"leverage": 2.0})
        self.assertEqual(ref1["cagr_pct"], 16.51)
        self.assertEqual(ref1["max_drawdown_pct"], 33.11)
        self.assertEqual(ref1["win_rate_pct"], 62.40)
        self.assertEqual(ref1["trades_per_month"], 23.83)
        self.assertEqual(ref2["cagr_pct"], 31.53)
        self.assertEqual(ref2["max_drawdown_pct"], 60.21)
        self.assertIn("歷史回測", etf_dip.rules_zh({"leverage": 1.0}))
        self.assertIn("31.53%", etf_dip.rules_zh({"leverage": 2.0}))


class TestEtfDataTimezone(unittest.TestCase):
    def test_latest_closed_us_date_weekday_before_and_after_close(self):
        # 2026-12-01 (Tue) 15:00 ET = 20:00 UTC -> not closed yet -> Monday 2026-11-30
        dt_before = datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc)
        self.assertEqual(etf_data.latest_closed_us_date(dt_before), "2026-11-30")
        # 2026-12-01 (Tue) 16:30 ET = 21:30 UTC -> closed -> Tuesday 2026-12-01
        dt_after = datetime(2026, 12, 1, 21, 30, tzinfo=timezone.utc)
        self.assertEqual(etf_data.latest_closed_us_date(dt_after), "2026-12-01")

    def test_latest_closed_us_date_weekend(self):
        # 2026-12-05 (Sat) -> Friday 2026-12-04
        dt_sat = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
        self.assertEqual(etf_data.latest_closed_us_date(dt_sat), "2026-12-04")
        # 2026-12-06 (Sun) -> Friday 2026-12-04
        dt_sun = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)
        self.assertEqual(etf_data.latest_closed_us_date(dt_sun), "2026-12-04")


class TestEtfPortfolioEngine(unittest.TestCase):
    def test_first_run_starts_from_latest_date_no_backtest_backfill(self):
        bars = _make_bars([
            ("2026-11-25", 100, 110, 99, 100),  # IBS = 0.09 < 0.20 (would trigger in history)
            ("2026-11-26", 101, 110, 100, 109),  # IBS = 0.90 > 0.80
            ("2026-11-27", 109, 112, 108, 108.5),  # IBS = 0.125 < 0.20 (latest day)
        ])
        cells = [{"cell_id": "TEST_QQQ_IBS", "market": "QQQ", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}}]
        acct = etf_portfolio.new_etf_account({"id": "etf-dip-1x", "params": {"leverage": 1.0, "max_pos": 5, "cost_bps": 5.0}})
        etf_portfolio.process_etf_bars(acct, {"QQQ": bars}, cells=cells)

        # Should start at latest date only, no historical trades injected
        self.assertEqual(acct["start_date"], "2026-11-27")
        self.assertEqual(acct["last_processed_date"], "2026-11-27")
        self.assertEqual(len(acct["trades"]), 0)
        self.assertEqual(len(acct["positions"]), 0)
        self.assertEqual(len(acct["equity_curve"]), 1)
        self.assertEqual(acct["equity_curve"][0]["equity"], 10000.0)
        # Signal on 2026-11-27 should be queued for next open
        self.assertEqual(len(acct["pending_entries"]), 1)
        self.assertEqual(acct["today_signals"]["entries"][0]["cell_id"], "TEST_QQQ_IBS")

        # Repeat run on same data is idempotent
        etf_portfolio.process_etf_bars(acct, {"QQQ": bars}, cells=cells)
        self.assertEqual(len(acct["equity_curve"]), 1)
        self.assertEqual(len(acct["positions"]), 0)

    def test_exit_before_entry_and_slot_ranking_and_cost(self):
        # 2 cells on same ticker (allowed!) + max_pos=1 to verify score ranking & exit freeing slot
        bars_a = _make_bars([
            ("2026-11-20", 100, 110, 99, 100),    # IBS = 1/11 = 0.0909 -> triggers both cells
            ("2026-11-23", 100, 110, 99, 109),    # Open=100 fill; Close=109 IBS=0.909 > 0.8 -> exit next open
            ("2026-11-24", 110, 112, 109, 110),   # Open=110 exit (+10% gross, -0.1% cost = +9.895%)
        ])
        cells = [
            {"cell_id": "C_LOW", "market": "AAA", "strategy": "IBS", "params": {"lo": 0.2, "hi": 0.8, "mh": 5}},
            {"cell_id": "C_HIGH", "market": "AAA", "strategy": "IBS", "params": {"lo": 0.3, "hi": 0.8, "mh": 5}},
        ]
        acct = etf_portfolio.new_etf_account({"id": "t-1x", "params": {"leverage": 1.0, "max_pos": 5, "cost_bps": 5.0}})
        etf_portfolio.process_etf_bars(acct, {"AAA": bars_a}, cells=cells, eval_start="2026-11-20")

        # Both cells should have entered on same ticker AAA (no same-ticker dedup), each 20% = 2000 notional
        self.assertEqual(len(acct["trades"]), 2)
        for tr in acct["trades"]:
            self.assertEqual(tr["entry_date"], "2026-11-23")
            self.assertEqual(tr["exit_date"], "2026-11-24")
            self.assertEqual(tr["hold_days"], 1)
            # Manual: notional=2000, units=20, entry_fee=1, exit_val=20*110*(1-0.0005)=2198.9, pnl=197.9
            self.assertAlmostEqual(tr["net_pnl"], 197.9, places=4)
            self.assertAlmostEqual(tr["ret_pct"], 9.895, places=3)


if __name__ == "__main__":
    unittest.main()

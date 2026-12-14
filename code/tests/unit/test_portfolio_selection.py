from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
import unittest

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.portfolio.construction.base import AllocationContext
from shiny_alpha.portfolio.selection import select_portfolio


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.day = date(2024, 12, 31)
        self.ranked = [SimpleNamespace(ticker=ticker) for ticker in "ABCDEFG"]
        self.config = BacktestConfig(selection="low_variance", selection_pool_size=6, holdings=5,
                                     covariance_sessions=32)

    def test_lowest_variance_combination_can_replace_a_high_rank_and_ignores_outside_shortlist(self):
        selected, ranks, metadata = select_portfolio(self.ranked, 5, self.context(), self.config)
        self.assertEqual([item.ticker for item in selected], list("ACDEF"))
        self.assertEqual([ranks[item.ticker] for item in selected], [1, 3, 4, 5, 6])
        self.assertEqual(metadata["selection_pool_count"], 6)
        self.assertEqual(metadata["selection_history_count"], 6)
        self.assertGreater(metadata["selection_estimated_volatility"], 0)
        self.assertEqual(metadata["selection_status"], "low_variance")

    def test_incomplete_history_falls_back_to_the_original_rank(self):
        selected, _, metadata = select_portfolio(self.ranked, 5, self.context(missing="EF"), self.config)
        self.assertEqual(selected, self.ranked[:5])
        self.assertEqual(metadata["selection_status"], "ranked_incomplete_history")
        self.assertEqual(metadata["selection_history_count"], 4)
        self.assertEqual(select_portfolio(self.ranked, 5, self.context(), replace(self.config, selection="rank")),
                         (self.ranked[:5], {}, {}))

    def context(self, missing=""):
        def returns(asof, names, sessions):
            self.assertEqual((asof, names, sessions), (self.day, list("ABCDEF"), 32))
            for offset in range(sessions):
                for ticker, sign_bit in zip(names, (1, 1, 2, 4, 8, 16)):
                    if offset == 0 and ticker in missing:
                        continue
                    yield {"ticker": ticker, "date": asof - timedelta(days=offset),
                           "return": .01 if offset & sign_bit else -.01}
            yield {"ticker": "A", "date": asof + timedelta(days=1), "return": 3}

        return AllocationContext(self.day, SimpleNamespace(returns_window=returns))

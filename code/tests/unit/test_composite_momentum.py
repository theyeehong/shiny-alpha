import unittest
from datetime import date
from types import SimpleNamespace

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.signals.momentum import CompositeMomentumSignal
from shiny_alpha.universe.selection import MembershipSelection, UniverseFilteredSignal


class CompositeMomentumTests(unittest.TestCase):
    def test_equal_percentile_average_uses_the_selected_complete_universe(self):
        scores = {
            3: {"A": 3.0, "B": 2.0, "C": 1.0, "X": 10.0, "SHORT": 99.0},
            6: {"A": 1.0, "B": 3.0, "C": 2.0, "X": -1.0, "SHORT": 99.0},
            12: {"A": 2.0, "B": 3.0, "C": 2.0, "X": 10.0},
        }

        def records(day, config):
            return [dict(ticker=ticker, security_id=ticker, score=score, raw_close=10,
                         volatility=0.2, average_dollar_volume=1_000_000)
                    for ticker, score in scores[config.lookback_months].items()]

        config = BacktestConfig(strategy="composite_momentum", lookback_months=[3, 6, 12])
        signal = CompositeMomentumSignal(config)
        universe = SimpleNamespace(select=lambda _: MembershipSelection(frozenset({"A", "B", "C", "SHORT"})))
        market = SimpleNamespace(momentum_features=records)
        day = date(2024, 1, 5)
        result = UniverseFilteredSignal(signal, universe).candidates(market, day)
        self.assertEqual([(item.ticker, item.score) for item in result],
                         [("B", 5 / 6), ("A", 5 / 12), ("C", 1 / 4)])
        all_scores = {item.ticker: item.score for item in signal.candidates(market, day)}
        self.assertAlmostEqual(all_scores["B"], 2 / 3)
        self.assertEqual([item.score for item in signal.rank_in_universe(market, day, {"A", "SHORT"})], [0.5])

    def test_tied_composite_scores_use_identity_order(self):
        config = BacktestConfig(strategy="composite_momentum", lookback_months=[3, 6])
        signal = CompositeMomentumSignal(config)

        def records(day, window):
            return [dict(ticker=ticker, security_id=identity, score=score, raw_close=10,
                         volatility=0.2, average_dollar_volume=1_000_000)
                    for ticker, identity, score in (("AAA", "2", window.lookback_months), ("ZZZ", "1", 4))]

        result = signal.candidates(SimpleNamespace(momentum_features=records), date(2024, 1, 5))
        self.assertEqual([(item.ticker, item.score) for item in result], [("ZZZ", 0.5), ("AAA", 0.5)])

    def test_composite_requires_multiple_distinct_lookbacks(self):
        for periods in (12, [12], [6, 6]):
            with self.subTest(periods=periods), self.assertRaises(ValueError):
                BacktestConfig(strategy="composite_momentum", lookback_months=periods)

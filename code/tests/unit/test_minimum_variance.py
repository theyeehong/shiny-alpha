from datetime import date, timedelta
from types import SimpleNamespace
import unittest

from shiny_alpha.portfolio.construction.base import AllocationContext
from shiny_alpha.portfolio.construction.minimum_variance import MinimumVariance


class ReturnHistory:
    def __init__(self, missing=None):
        self.missing = missing
        self.cutoff = date(2024, 1, 8)

    def returns_window(self, asof, tickers, sessions):
        assert asof == self.cutoff and tickers == ["A", "B", "C"] and sessions == 8
        for offset in range(8):
            x = 1 if offset & 1 else -1
            y = 1 if offset & 2 else -1
            z = 1 if offset & 4 else -1
            for ticker, value in zip(tickers, (x, .8 * x + .6 * y, z)):
                if self.missing != (ticker, offset):
                    yield {"ticker": ticker, "date": asof - timedelta(days=offset), "return": .01 * value}
        yield {"ticker": "A", "date": asof + timedelta(days=1), "return": 50}


class MinimumVarianceTests(unittest.TestCase):
    def test_correlated_pair_gets_less_weight_with_shrinkage_and_caps(self):
        candidates = [SimpleNamespace(ticker=ticker) for ticker in ("A", "B", "C")]
        history = ReturnHistory()
        context = AllocationContext(history.cutoff, history)
        method = MinimumVariance(1, sessions=8, shrinkage=.25)
        weights = method.weights(candidates, context)
        # Shrinking the sample toward identity changes .8 correlation to .6.
        self.assertAlmostEqual(weights["A"], 1 / 3.6, places=9)
        self.assertAlmostEqual(weights["B"], 1 / 3.6, places=9)
        self.assertAlmostEqual(weights["C"], 1.6 / 3.6, places=9)
        self.assertEqual(method.decision_metadata["allocation_covariance_rows"], 8)
        capped = MinimumVariance(.4, sessions=8).weights(candidates, context)
        for name, expected in zip(("A", "B", "C"), (.3, .3, .4)):
            self.assertAlmostEqual(capped[name], expected, places=9)

    def test_gapped_history_falls_back_and_an_infeasible_cap_leaves_cash(self):
        candidates = [SimpleNamespace(ticker=ticker) for ticker in ("A", "B", "C")]
        history = ReturnHistory(missing=("A", 2))
        context = AllocationContext(history.cutoff, history)
        method = MinimumVariance(1, sessions=8)
        self.assertEqual(method.weights(candidates, context), dict.fromkeys(("A", "B", "C"), 1 / 3))
        self.assertEqual(method.decision_metadata, {"allocation_status": "equal_weight_incomplete_history",
                                                    "allocation_covariance_rows": 7})
        method = MinimumVariance(.2, sessions=8)
        for weight in method.weights(candidates, context).values():
            self.assertAlmostEqual(weight, .2)
        self.assertEqual(method.decision_metadata["allocation_status"], "position_cap")

"""Compare batched outputs with the scalar indicator rules."""

import importlib.util
import math
from dataclasses import replace
from datetime import date, timedelta
from statistics import fmean, pstdev, stdev
import unittest

from shiny_alpha.signals.indicator_batch import IndicatorBatch, IndicatorPeriods, bollinger_bands
from shiny_alpha.signals.indicators import RollingMean, WilderRsi
from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.backtest.models import Bar
from shiny_alpha.portfolio.construction import constructor
from shiny_alpha.signals.batched_indicators import BatchedIndicatorSignal
from shiny_alpha.strategies.registry import strategy_definition
from tests.fixtures.backtest_market import MemoryMarket, MemoryRecorder, ZeroFees


class IndicatorMarket(MemoryMarket):
    def __init__(self):
        super().__init__()
        self.sessions = [date(2024, 1, 1) + timedelta(days=i) for i in range(100)]
        self.dates = self.sessions[31:]
        self.benchmark = {}
        self.prices = {}
        for i, day in enumerate(self.sessions):
            self.benchmark[day] = Bar("SPY", day, 100, 100, 100, 100, 1_000_000)
            for ticker, offset in (("AAA", 0), ("ACQ", 2)):
                def price(day_index):
                    return 40 + day_index * 0.04 + (0, 4, 6, 5, 3, 2, -4, -6, -2, 3)[(day_index + offset) % 10]
                close = price(i)
                volume = None if i == 42 and ticker == "AAA" else 1_000_000
                self.prices[day, ticker] = Bar(ticker, day, price(i - 1), close, close, close, volume)

    def indicator_observations(self, start, end):
        return [(day, ticker, bar.close, bar.closeunadj, bar.volume, self.security_id(ticker), "Domestic Common Stock")
                for (day, ticker), bar in self.prices.items() if start <= day <= end]

    def indicator_history(self, start, end):
        yield from sorted(self.indicator_observations(start, end), key=lambda row: (row[1], row[0]))


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ("numpy", "numba")),
                     "Install .[indicators] for batched indicator tests")
class IndicatorBatchTests(unittest.TestCase):
    def test_batched_windows_match_scalar_reference_with_gaps(self):
        import numpy as np
        closes = np.asarray([
            [10, 99, 3], [11, 99, 2], [13, 99, 5], [12, 99, 8],
            [11, 99, np.nan], [np.nan, 99, 0], [8, 99, 7], [7, 99, 8],
            [9, 99, 9], [10, 99, 10], [12, 99, 11],
        ])
        periods = IndicatorPeriods(bollinger=(3, 4), rsi=(2, 3), volatility=(2, 4))
        result = IndicatorBatch(periods, "cpu").calculate(closes, first_output=2)
        expected = {key: np.full(closes.shape, np.nan) for key in result}
        for ticker, series in enumerate(closes.T):
            for period in (2, 3, 4):
                rolling = RollingMean(period, track_spread=True)
                rsi = WilderRsi(period)
                returns = []
                previous = None
                for day, value in enumerate(series.tolist()):
                    if not math.isfinite(value) or value <= 0:
                        rolling = RollingMean(period, track_spread=True)
                        rsi, returns, previous = WilderRsi(period), [], None
                        continue
                    if previous is not None:
                        rsi.add(value - previous)
                        returns.append(math.log(value / previous))
                    rolling.add(value)
                    previous = value
                    if period in periods.bollinger and rolling.mean is not None:
                        expected["bollinger_mean", period][day, ticker] = rolling.mean
                        expected["bollinger_std", period][day, ticker] = rolling.spread(rolling.mean)
                    if period in periods.rsi and rsi.value is not None:
                        expected["rsi", period][day, ticker] = rsi.value
                    if period in periods.volatility and len(returns) >= period:
                        expected["volatility", period][day, ticker] = stdev(returns[-period:]) * math.sqrt(252)
        for key in result:
            with self.subTest(indicator=key):
                np.testing.assert_allclose(result[key], expected[key][2:], atol=1e-10, equal_nan=True)
        lower, upper = bollinger_bands(result, 3, width=2.5)
        self.assertEqual(lower[0, 1], 99)
        self.assertEqual(upper[0, 1], 99)

    def test_future_prices_leave_prior_outputs_unchanged(self):
        import numpy as np
        prices = np.arange(1, 65, dtype=float).reshape((16, 4))
        runner = IndicatorBatch(IndicatorPeriods((3,), (3,), (3,)), "cpu")
        original = runner.calculate(prices)
        prices[8:] = np.nan
        changed = runner.calculate(prices)
        for key in original:
            np.testing.assert_array_equal(original[key][:8], changed[key][:8])

    def test_nearly_flat_window_is_independent_of_prior_large_prices(self):
        import numpy as np
        old = [36236531.48136386, 54965090.03819472, 17613075.91111243, 48333377.67352141,
               15096976.072438266, 36573280.02006455, 73067074.86544889, 34461460.933039404,
               27926205.095925473, 72728271.62362288]
        current = [1 + (i % 3) * 0.000001 for i in range(30)]
        prices = np.asarray(old + current).reshape(-1, 1)
        runner = IndicatorBatch(IndicatorPeriods(bollinger=(10,), rsi=(), volatility=()), "cpu")
        result = runner.calculate(prices)
        midpoint = result["bollinger_mean", 10][19, 0]
        spread = result["bollinger_std", 10][19, 0]
        self.assertAlmostEqual(midpoint, fmean(current[:10]), places=14)
        self.assertAlmostEqual(spread, pstdev(current[:10]), places=14)
        constant = np.asarray(old + [1.25] * 10).reshape(-1, 1)
        self.assertEqual(runner.calculate(constant)["bollinger_std", 10][-1, 0], 0.0)

    def test_periods_are_unique_and_positive(self):
        with self.assertRaises(ValueError):
            IndicatorPeriods(bollinger=(2, 2))
        with self.assertRaises(ValueError):
            IndicatorPeriods(volatility=(1,))

    def test_batched_equity_signals_replay_the_same_trades_and_equity(self):
        market = IndicatorMarket()
        for strategy in ("rsi", "bollinger"):
            with self.subTest(strategy=strategy):
                config = BacktestConfig(
                    start=market.dates[0], end=market.dates[-1], strategy=strategy, rebalance="daily",
                    holdings=1, allocation="inverse_volatility", volatility_sessions=4,
                    liquidity_sessions=3, min_average_dollar_volume=1,
                    rsi_period=3, rsi_trend_sessions=8, rsi_entry=49, rsi_exit=65,
                    bollinger_period=4, bollinger_width=0.95, slippage_bps=0,
                )
                batched = replace(config, indicator_backend="batched_cpu")
                results = []
                for cfg, signal in ((config, strategy_definition(strategy).factory(config)),
                                    (batched, BatchedIndicatorSignal(batched, market))):
                    records = MemoryRecorder()
                    simulate(market, cfg, signal, constructor(cfg.allocation, cfg.max_weight),
                             ZeroFees(), [], records.emit)
                    results.append(records.rows)
                self.assertTrue(any(order["side"] == "sell" for order in results[0]["orders"]))
                for ledger in ("orders", "actions", "holdings", "equity"):
                    self.assertEqual(results[0][ledger], results[1][ledger])

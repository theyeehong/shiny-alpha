"""Hand-calculated indicator and close-to-next-open execution regressions."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import unittest

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.backtest.models import Bar
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.signals.indicators import BollingerSignal, RsiSignal, WilderRsi
from shiny_alpha.universe.selection import MembershipSelection, UniverseFilteredSignal
from tests.fixtures.backtest_market import MemoryMarket, MemoryRecorder, ZeroFees


class IndicatorMarket(MemoryMarket):
    def __init__(self, prices, *, opening_overrides=None):
        super().__init__()
        self.sessions = []
        day = date(2020, 1, 2)
        while len(self.sessions) < len(prices):
            if day.weekday() < 5:
                self.sessions.append(day)
            day += timedelta(days=1)
        self.dates = self.sessions[1:]
        self.benchmark = {day: Bar("SPY", day, 100, 100, 100, 100, 1000000)
                          for day in self.sessions}
        opening_overrides = opening_overrides or {}
        self.prices = {
            (day, "AAA"): Bar("AAA", day, opening_overrides.get(i, price), price,
                              price, price, 1000000)
            for i, (day, price) in enumerate(zip(self.sessions, prices))
        }

    def indicator_observations(self, start, end):
        return [(day, ticker, bar.close, bar.closeunadj, bar.volume,
                 self.security_id(ticker), "Domestic Common Stock")
                for (day, ticker), bar in self.prices.items() if start <= day <= end]


class IndicatorTests(unittest.TestCase):
    def test_wilder_rsi_two_periods(self):
        rsi = WilderRsi(2)
        rsi.add(4)
        self.assertIsNone(rsi.value)
        rsi.add(-2)
        self.assertAlmostEqual(rsi.value, 100 * 2 / 3)
        rsi.add(-4)
        self.assertAlmostEqual(rsi.value, 100 / 3.5)
        rsi.add(3)
        self.assertAlmostEqual(rsi.value, 200 / 3.25)

    def run_case(self, market, strategy, signal_type, **params):
        config = BacktestConfig(
            start=market.dates[0], end=market.dates[-1], strategy=strategy,
            rebalance="daily", holdings=1, max_weight=.5, cash_reserve=0,
            initial_capital=1000, slippage_bps=0, liquidity_sessions=1,
            min_average_dollar_volume=0, **params,
        )
        records = MemoryRecorder()
        base_signal = signal_type(config)

        class Membership:
            def select(self, asof):
                # Entry is eligible, but the stock leaves the universe before
                # its eventual exit. The strategy must still manage the holding.
                ids = frozenset({"001"}) if asof <= market.sessions[-3] else frozenset()
                return MembershipSelection(ids, len(ids))

        signal = UniverseFilteredSignal(base_signal, Membership())
        simulate(market, config, signal, EqualWeight(.5), ZeroFees(), [], records.emit)
        return records.rows

    def test_rsi_holds_until_recovery_then_fills_at_next_open(self):
        market = IndicatorMarket([20,20,20,20,20,100,85,70,62,58,60,61,65,66])
        rows = self.run_case(market, "rsi", RsiSignal, rsi_period=2, rsi_trend_sessions=10)
        buy, sell = rows["orders"]
        self.assertEqual((buy["decision_date"], buy["date"], buy["fill_price"]),
                         (market.sessions[9], market.sessions[10], Decimal(60)))
        self.assertEqual((sell["decision_date"], sell["date"], sell["reason"], sell["fill_price"]),
                         (market.sessions[12], market.sessions[13], "rsi_recovery", Decimal(66)))
        self.assertEqual(rows["equity"][-1]["equity"], Decimal(1048))

    def test_rsi_trend_break_sells_before_rsi_recovery(self):
        market = IndicatorMarket([20,20,20,20,20,100,85,70,62,58,20,21,22],
                                 opening_overrides={10:60})
        rows = self.run_case(market, "rsi", RsiSignal, rsi_period=2, rsi_trend_sessions=10)
        buy, sell = rows["orders"]
        self.assertEqual((buy["date"], sell["decision_date"], sell["date"], sell["reason"]),
                         (market.sessions[10], market.sessions[10], market.sessions[11], "rsi_trend_break"))

    def test_bollinger_holds_from_lower_to_upper_band(self):
        market = IndicatorMarket([100] * 19 + [80,90,130,120])
        rows = self.run_case(market, "bollinger", BollingerSignal)
        buy, sell = rows["orders"]
        self.assertEqual((buy["decision_date"], buy["date"], buy["quantity"]),
                         (market.sessions[19], market.sessions[20], Decimal(6)))
        self.assertEqual((sell["decision_date"], sell["date"], sell["reason"]),
                         (market.sessions[21], market.sessions[22], "bollinger_upper_band"))
        self.assertEqual(rows["equity"][-1]["equity"], Decimal(1180))

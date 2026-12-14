from datetime import date
from decimal import Decimal
from dataclasses import replace
from pathlib import Path
import unittest

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.backtest.models import Action, Bar, BacktestDataError, Portfolio, RebalancePlan
from shiny_alpha.execution.corporate_actions import before_open
from shiny_alpha.execution.settlement_reviews import apply_settlement_reviews, load_settlement_reviews
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from tests.fixtures.backtest_market import MemoryMarket, MemoryRecorder, FixedSignal, ZeroFees


class SpinoffTests(unittest.TestCase):
    def setUp(self):
        self.market, self.records = MemoryMarket(), MemoryRecorder()
        self.day = self.market.dates[1]
        self.config = BacktestConfig(start=self.market.dates[0], end=self.market.dates[-1], holdings=1,
                                    max_weight=1, cash_reserve=0, slippage_bps=0)
        for day in self.market.sessions:
            self.market.prices[(day, "AAA")] = Bar("AAA", day, 100 if day < self.day else 90,
                100 if day < self.day else 90, 100, 100 if day < self.day else 90, 1000000)
            if day >= self.day:
                self.market.prices[(day, "ACQ")] = Bar("ACQ", day, 100, 100, 100, 100, 1000000)
        self.market.events = [Action("AAA", self.day, "spinoff", .1, "ACQ"),
            Action("AAA", self.day, "spinoffdividend", 10, "ACQ"),
            Action("ACQ", self.day, "spunofffrom", .1, "AAA")]

    def run_engine(self, *, source_basis=None):
        return simulate(self.market, self.config, FixedSignal(), EqualWeight(1), ZeroFees(), [],
                        self.records.emit, source_dividend_basis=source_basis)

    def test_spinoff_retains_parent_and_adds_receiving_shares_without_cash_or_tax(self):
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(50), "ACQ": Decimal(5)})
        self.assertEqual(portfolio.cash, 0)
        self.assertTrue(all(row["equity"] == 5000 for row in self.records.rows["equity"]))
        self.assertTrue(all(row.get("cash", 0) == 0 for row in self.records.rows["actions"]))
        self.assertFalse(any(row.get("withholding", 0) or row.get("gross_dividend", 0) for row in self.records.rows["actions"]))

    def test_fractional_ggp_style_ratio_is_retained_exactly(self):
        ratio, value = .098344, 3.5564
        for day in self.market.sessions:
            self.market.prices[(day, "AAA")] = Bar("AAA", day, 100 if day < self.day else 100-value,
                100 if day < self.day else 100-value, 100, 100 if day < self.day else 100-value, 1000000)
        self.market.events[0] = Action("AAA", self.day, "spinoff", ratio, "ACQ")
        self.market.events[1] = Action("AAA", self.day, "spinoffdividend", value, "ACQ")
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions["ACQ"], Decimal("4.917200"))
        self.assertEqual(portfolio.cash, 0)

    def test_split_adjusted_non_cash_value_matches_ets1_price_factor(self):
        self.config = replace(self.config, initial_capital=2075)
        for day in self.market.sessions:
            before = day < self.day
            self.market.prices[day, "AAA"] = Bar(
                "AAA", day, 166 if before else 112, 166 if before else 110,
                105.281 if before else 110, 20.75 if before else 13.75, 1000000,
            )
            self.market.prices[day, "ACQ"] = Bar("ACQ", day, 13.89, 14.19, 14.19, 14.19, 1000000)
        self.market.events = [
            Action("AAA", self.day, "spinoff", .5131, "ACQ"),
            Action("AAA", self.day, "spinoffdividend", 63.44, "ACQ"),
        ]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(100), "ACQ": Decimal("51.3100")})
        self.assertEqual(portfolio.cash, 0)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], Decimal("2103.0889"))
        check = next(row for row in self.records.rows["actions"]
                     if row["action"] == "spinoff_adjustment_validated")
        self.assertEqual(check["basis"], "split_adjusted_source_valuation")
        self.assertIn("7.93 USD per raw parent share", check["reason"])

    def test_buy_on_distribution_date_does_not_receive_previous_holder_stock(self):
        self.day = self.market.dates[0]
        self.market.events = [Action("AAA", self.day, "spinoff", .1, "ACQ"),
                              Action("AAA", self.day, "spinoffdividend", 10, "ACQ")]
        for day in self.market.dates:
            self.market.prices[(day, "AAA")] = Bar("AAA", day, 90, 90, 100, 90, 1000000)
        portfolio = self.run_engine()
        self.assertNotIn("ACQ", portfolio.positions)
        self.assertEqual(portfolio.positions["AAA"], 50)
        self.assertEqual(portfolio.cash, 500)

    def test_sale_on_distribution_date_keeps_receipt_under_frozen_plan(self):
        portfolio = Portfolio(Decimal(0), {"AAA": Decimal(10), "ACQ": Decimal(5)})
        plan = RebalancePlan(self.market.dates[0], {"AAA": Decimal(0), "ACQ": Decimal(0)}, [], {})
        receipts = []
        before_open(portfolio, plan, self.market.events, self.day, self.records.emit, spinoff_receipts=receipts)
        from shiny_alpha.execution.orders import execute_plan
        execute_plan(portfolio, plan, self.market.bars(self.day, {"AAA", "ACQ"}), ZeroFees(), 0,
                     self.day, self.market, self.records.emit)
        self.assertEqual(portfolio.positions, {"ACQ": Decimal(1)})
        self.assertEqual(portfolio.cash, 1400)
        self.assertEqual(receipts[0].parent_quantity, 10)

    def test_child_opening_price_is_not_used_to_invent_a_cash_exit(self):
        for day in self.market.dates[1:]:
            self.market.prices[(day, "ACQ")] = Bar("ACQ", day, 120, 120, 120, 120, 1000000)
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions["ACQ"], 5)
        self.assertEqual(portfolio.cash, 0)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], 5100)

    def test_missing_receiving_price_stops_without_a_cash_substitute(self):
        self.market.prices.pop((self.day, "ACQ"))
        with self.assertRaisesRegex(BacktestDataError, "Missing spinoff receiving price"):
            self.run_engine()

    def test_ratio_or_valuation_without_the_matching_pair_still_stops(self):
        for remaining in ("spinoff", "spinoffdividend"):
            with self.subTest(remaining=remaining):
                self.market.events = [Action("AAA", self.day, remaining, .1 if remaining == "spinoff" else 10, "ACQ")]
                with self.assertRaisesRegex(BacktestDataError, "Unpaired spinoff"):
                    self.run_engine()

    def test_parent_adjustment_mismatch_still_stops(self):
        self.market.events[1] = Action("AAA", self.day, "spinoffdividend", 50, "ACQ")
        with self.assertRaisesRegex(BacktestDataError, "Spinoff valuation/adjustment mismatch"):
            self.run_engine()

    def test_child_same_day_economic_event_is_not_silently_misordered(self):
        self.market.events.append(Action("ACQ", self.day, "split", 2))
        with self.assertRaisesRegex(BacktestDataError, "linked spinoff"):
            self.run_engine()

    def test_duplicate_pair_is_not_double_counted(self):
        self.market.events.append(self.market.events[0])
        with self.assertRaisesRegex(BacktestDataError, "Duplicate spinoff"):
            self.run_engine()

    def test_invalid_ratio_is_not_converted_into_a_stock_balance(self):
        for value in (None, 0, -1, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.market.events[0] = Action("AAA", self.day, "spinoff", value, "ACQ")
                with self.assertRaisesRegex(BacktestDataError, "finite and positive"):
                    self.run_engine()

    def test_simultaneous_cash_dividend_is_separated_from_noncash_value(self):
        for day in self.market.dates[1:]:
            self.market.prices[(day, "AAA")] = Bar("AAA", day, 89, 89, 100, 89, 1000000)
        self.market.events.append(Action("AAA", self.day, "dividend", 1))
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(50), "ACQ": Decimal(5)})
        self.assertEqual(portfolio.cash, 35)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], 4985)
        cash_dividends = [row for row in self.records.rows["actions"] if row["action"] == "cash_dividend_ex_date_close"]
        self.assertEqual(len(cash_dividends), 1)
        self.assertEqual(cash_dividends[0]["gross_dividend"], 50)

    def test_split_adjusted_spinoff_and_cash_dividend_reconcile_separately(self):
        # 1/2 price factor. Stock receipt is worth $10 and cash is $1 per
        # parent share. The adjusted close stays level across the $11 drop.
        for day in self.market.sessions:
            price = 100 if day < self.day else 89
            self.market.prices[day, "AAA"] = Bar("AAA", day, 2 * price, 2 * price,
                                                178, price, 1000000)
        self.market.events[1] = Action("AAA", self.day, "spinoffdividend", 20, "ACQ")
        self.market.events.append(Action("AAA", self.day, "dividend", 2))
        portfolio = self.run_engine(source_basis="split_adjusted")
        self.assertEqual(portfolio.positions["ACQ"], 5)
        self.assertEqual(portfolio.cash, 35)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], 4985)

    def test_same_parent_split_and_spinoff_needs_explicit_ordering(self):
        self.market.events.append(Action("AAA", self.day, "split", 2))
        with self.assertRaisesRegex(BacktestDataError, "combined with a split"):
            self.run_engine()

    def test_corteva_review_credits_pre_split_shares_and_preserves_parent_order(self):
        day = date(2019, 6, 3)
        prior = date(2019, 5, 31)
        path = Path(__file__).resolve().parents[2] / "configs/data/settlement_reviews.toml"
        review = next(item for item in load_settlement_reviews(path) if item.security_id == "199776")
        source = [replace(item, ticker="DD") for item in review.source_legs]
        with self.assertRaisesRegex(BacktestDataError, "conflicts"):
            apply_settlement_reviews(source[:-1], [review], prior, day, {"DD": "199776"})
        events = apply_settlement_reviews(source, [review], prior, day, {"DD": "199776"})
        portfolio = Portfolio(Decimal(0), {"DD": Decimal(19)})
        plan = RebalancePlan(prior, {"DD": Decimal(12)}, [], {})
        receipts = []
        ratios, dividends, _ = before_open(portfolio, plan, events, day, self.records.emit,
                                           spinoff_receipts=receipts)
        self.assertAlmostEqual(float(portfolio.positions["DD"]), 19 / 3)
        self.assertAlmostEqual(float(portfolio.positions["CTVA"]), 19 / 3)
        self.assertAlmostEqual(float(plan.targets["DD"]), 4)
        self.assertEqual(plan.targets["CTVA"], portfolio.positions["CTVA"])
        self.assertAlmostEqual(ratios["DD"], 1 / 3)
        self.assertEqual(receipts[0].parent_quantity, 19)
        self.assertFalse(dividends)
        self.assertEqual(portfolio.cash, 0)
        self.assertEqual([row["action"] for row in self.records.rows["actions"]],
                         ["spinoff", "spinoffdividend", "split"])

    def test_multiple_children_are_added_and_parent_values_reconcile_in_total(self):
        self.market.security_id = lambda ticker: {"AAA": "001", "ACQ": "002", "BBB": "003"}[ticker]
        for day in self.market.dates[1:]:
            self.market.prices[(day, "AAA")] = Bar("AAA", day, 70, 70, 100, 70, 1000000)
            self.market.prices[(day, "BBB")] = Bar("BBB", day, 100, 100, 100, 100, 1000000)
        self.market.events += [Action("AAA", self.day, "spinoff", .2, "BBB"),
                               Action("AAA", self.day, "spinoffdividend", 20, "BBB")]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(50), "ACQ": Decimal(5), "BBB": Decimal(10)})
        self.assertEqual(self.records.rows["equity"][-1]["equity"], 5000)
        self.assertEqual(portfolio.cash, 0)

    def test_receipt_preserves_the_previously_planned_child_buy_delta(self):
        portfolio = Portfolio(Decimal(500), {"AAA": Decimal(10)})
        plan = RebalancePlan(self.market.dates[0], {"AAA": Decimal(0), "ACQ": Decimal(3)}, ["ACQ"], {})
        before_open(portfolio, plan, self.market.events, self.day, self.records.emit)
        from shiny_alpha.execution.orders import execute_plan
        execute_plan(portfolio, plan, self.market.bars(self.day, {"AAA", "ACQ"}), ZeroFees(), 0,
                     self.day, self.market, self.records.emit)
        self.assertEqual(portfolio.positions, {"ACQ": Decimal(4)})
        buy = next(row for row in self.records.rows["orders"] if row["side"] == "buy")
        self.assertEqual(buy["quantity"], 3)
        self.assertEqual(portfolio.cash, 1100)

    def test_acquisition_receipts_share_the_same_frozen_plan_protection(self):
        portfolio = Portfolio(Decimal(0), {"AAA": Decimal(10), "ACQ": Decimal(5)})
        plan = RebalancePlan(self.market.dates[0], {"AAA": Decimal(0), "ACQ": Decimal(0)}, [], {})
        before_open(portfolio, plan, [Action("AAA", self.market.dates[0], "acquisitionstock", .5, "ACQ")],
                    self.day, self.records.emit)
        from shiny_alpha.execution.orders import execute_plan
        execute_plan(portfolio, plan, self.market.bars(self.day, {"AAA", "ACQ"}), ZeroFees(), 0,
                     self.day, self.market, self.records.emit)
        self.assertEqual(portfolio.positions, {"ACQ": Decimal(5)})
        self.assertEqual(portfolio.cash, 500)

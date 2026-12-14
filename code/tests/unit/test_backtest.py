import csv
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.backtest.models import Action, Bar, BacktestDataError
from shiny_alpha.execution.fees.moomoo_malaysia import MoomooMalaysiaFees
from shiny_alpha.execution.otc_notices import OtcNotice, load_otc_notices
from shiny_alpha.execution.corporate_actions import (
    distribution_bounds_per_raw_share, distribution_per_raw_share, split_ratio_bounds,
)
from shiny_alpha.portfolio.construction.base import AllocationContext
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.portfolio.construction.inverse_volatility import InverseVolatility
from shiny_alpha.reporting.backtest import ResultWriter
from shiny_alpha.research.accounting import reconcile_ledgers
from shiny_alpha.research.metrics import performance
from shiny_alpha.signals.base import Candidate
from shiny_alpha.strategies.rebalance import scheduled_decision, shift_months
from tests.fixtures.backtest_market import FixedSignal, MemoryMarket, MemoryRecorder, ZeroFees


class BacktestUnitTests(unittest.TestCase):
    def setUp(self):
        self.market = MemoryMarket()
        self.config = BacktestConfig(start=self.market.dates[0], end=self.market.dates[-1], holdings=1,
                                     max_weight=1, cash_reserve=0, slippage_bps=0)
        self.records = MemoryRecorder()

    def run_engine(self, **kwargs):
        return simulate(self.market, kwargs.get("config", self.config), FixedSignal(), EqualWeight(1),
                        kwargs.get("fees", ZeroFees()), kwargs.get("overrides", []), self.records.emit,
                        otc_notices=kwargs.get("otc_notices"))

    def otc_notice(self, published_at, last_session):
        return {"001": OtcNotice("001", datetime.fromisoformat(published_at), last_session,
                                "https://example.com/notice", "https://example.com/suspension")}

    def test_otc_exit_uses_next_usable_open_outside_rebalance_schedule(self):
        published, first_open, last_open = self.market.dates[1:]
        self.market.prices[(first_open, "AAA")] = replace(self.market.prices[(first_open, "AAA")], volume=0)
        self.market.prices[(last_open, "AAA")] = replace(self.market.prices[(last_open, "AAA")], open=90)
        portfolio = self.run_engine(otc_notices=self.otc_notice("2020-01-03T17:00:00-05:00", last_open))
        buy, sell = self.records.rows["orders"]
        self.assertLess(buy["date"], published)
        self.assertEqual(sell["decision_date"], published)
        self.assertEqual(sell["date"], last_open)
        self.assertEqual(sell["reason"], "announced_otc_move")
        self.assertEqual(sell["reference_open"], 90)
        self.assertEqual(portfolio.cash, 4500)
        self.assertFalse(portfolio.positions)

    def test_otc_notice_blocks_previously_planned_buy(self):
        portfolio = self.run_engine(otc_notices=self.otc_notice("2020-01-01T17:00:00-05:00", self.market.dates[-1]))
        order, = self.records.rows["orders"]
        self.assertEqual((order["side"], order["status"], order["reason"]),
                         ("buy", "rejected", "announced_otc_move"))
        self.assertEqual(portfolio.cash, 5000)
        self.assertFalse(portfolio.positions)

    def test_otc_notice_after_last_exchange_open_does_not_backdate_a_sale(self):
        last_open = self.market.dates[1]
        with self.assertRaisesRegex(BacktestDataError, "No eligible exchange exit for AAA"):
            self.run_engine(otc_notices=self.otc_notice("2020-01-03T17:00:00-05:00", last_open))
        buy, = self.records.rows["orders"]
        self.assertEqual(buy["side"], "buy")

    def test_preopen_otc_notice_exits_on_final_exchange_session_and_replays(self):
        notice = load_otc_notices(Path(__file__).resolve().parents[2] / "configs/data/otc_notices.toml")["195957"]
        self.assertTrue(notice.active_on(date(2024, 2, 28)))
        self.assertFalse(notice.active_on(date(2024, 2, 27)))
        bought, exit_day, suspended = self.market.dates[:3]
        notice = replace(notice, security_id="001", last_exchange_session=exit_day,
                         published_at=notice.published_at.replace(year=exit_day.year,
                                                                  month=exit_day.month, day=exit_day.day))
        self.market.events = [Action("AAA", exit_day, "delisted")]
        del self.market.prices[(suspended, "AAA")]
        config = replace(self.config, end=suspended)
        self.market.dates = [bought, exit_day, suspended]
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            writer = ResultWriter(folder)
            try:
                portfolio = simulate(self.market, config, FixedSignal(), EqualWeight(1),
                                     ZeroFees(), [], writer.emit, otc_notices={"001": notice})
            finally:
                writer.close()
            self.assertFalse(portfolio.positions)
            self.assertEqual(portfolio.cash, Decimal(5000))
            with (folder / "orders.csv").open(newline="") as stream:
                _, sale = list(csv.DictReader(stream))
            self.assertEqual(
                (sale["date"], sale["decision_date"], sale["decision_session"], sale["reason"]),
                (exit_day.isoformat(), exit_day.isoformat(), "announcement", "announced_otc_move"),
            )
            manifest = {"otc_notices": {"records": [notice.provenance()]}}
            (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            audit = json.loads(reconcile_ledgers(folder, 5000).read_text())
            self.assertEqual(audit["status"], "passed", audit["errors"])

            late = replace(notice, published_at=notice.published_at.replace(hour=9, minute=30))
            self.assertFalse(late.active_on(exit_day))
            (folder / "manifest.json").write_text(
                json.dumps({"otc_notices": {"records": [late.provenance()]}}), encoding="utf-8")
            audit = json.loads(reconcile_ledgers(folder, 5000).read_text())
            self.assertEqual(audit["status"], "failed")
            self.assertIn("verified pre-open exit notice", audit["errors"][0])

    def test_announced_spinoff_exits_before_unpriced_distribution_then_allows_reentry(self):
        bought, published, exit_day, event_day, resume = [date(2011, 12, day) for day in (1, 2, 5, 6, 12)]
        next_day = date(2011, 12, 13)
        self.market.sessions = [date(2011, 11, 30), bought, published, exit_day, event_day,
                                date(2011, 12, 9), resume, next_day]
        self.market.dates = self.market.sessions[1:]
        self.market.benchmark = {day: Bar("SPY", day, 100, 100, 100, 100, 1000000) for day in self.market.sessions}
        self.market.prices = {(day, "AAA"): Bar("AAA", day, 100, 100, 100, 100, 1000000)
                              for day in self.market.sessions}
        self.market.events = [Action("AAA", event_day, "spinoff", .5, "ACQ"),
                              Action("AAA", event_day, "spinoffdividend", 10, "ACQ")]
        notice = OtcNotice("001", published, exit_day, "https://example.com/notice",
                           "https://example.com/distribution", "spinoff", resume)
        config = replace(self.config, start=bought, end=next_day, rebalance="weekly")
        portfolio = self.run_engine(config=config, otc_notices={"001": notice})
        self.assertEqual([(row["date"], row["side"]) for row in self.records.rows["orders"]],
                         [(bought, "buy"), (exit_day, "sell"), (resume, "buy")])
        self.assertEqual(self.records.rows["orders"][1]["reason"], "announced_spinoff")
        self.assertFalse(self.records.rows["actions"])
        self.assertEqual(portfolio.positions, {"AAA": Decimal(50)})

    def test_reviewed_exit_uses_next_session_and_notice_reason(self):
        path = Path(__file__).resolve().parents[2] / "configs/data/otc_notices.toml"
        notices = load_otc_notices(path)
        cases = (
            ("634826", date(2021, 9, 14), date(2021, 9, 16), "announced_unit_retirement"),
            ("116362", date(2005, 4, 12), date(2005, 4, 15), "announced_merger_election"),
            ("186569", date(2010, 3, 31), date(2010, 4, 5), "announced_merger_election"),
            ("197884", date(2017, 4, 12), date(2017, 4, 24), "announced_merger_election"),
        )
        for security_id, publication_date, last_session, reason in cases:
            with self.subTest(security_id=security_id):
                notice = notices[security_id]
                self.assertEqual(notice.publication_date, publication_date)
                self.assertEqual(notice.last_exchange_session, last_session)
                published, next_session = self.market.dates[1:3]
                notice = replace(notice, security_id="001", published_at=published,
                                 last_exchange_session=next_session)
                self.assertFalse(notice.active_on(published))
                self.records = MemoryRecorder()
                portfolio = self.run_engine(otc_notices={"001": notice})
                _, sell = self.records.rows["orders"]
                self.assertEqual(
                    (sell["decision_date"], sell["date"], sell["execution_session"], sell["reason"]),
                    (published, next_session, "open", reason),
                )
                self.assertFalse(portfolio.positions)

    def test_cash_and_fixed_prior_close_targets(self):
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(50)})
        self.assertEqual(portfolio.cash, 0)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], 5000)
        self.assertLess(self.records.rows["orders"][0]["decision_date"], self.records.rows["orders"][0]["date"])

    def test_opening_gap_rejects_the_fixed_order_instead_of_future_price_resizing(self):
        first = self.market.dates[0]
        self.market.prices[(first, "AAA")] = Bar("AAA", first, 200, 200, 200, 200, 1000000)
        portfolio = self.run_engine()
        self.assertEqual(portfolio.cash, 5000)
        self.assertFalse(portfolio.positions)
        order = self.records.rows["orders"][0]
        self.assertEqual(order["quantity"], 50)
        self.assertEqual(order["reason"], "insufficient_cash_at_fill")

    def test_split_preserves_value_and_updates_shares_once(self):
        split_date = self.market.dates[1]
        for day in self.market.sessions:
            self.market.prices[(day, "AAA")] = (Bar("AAA", day, 50, 50, 50, 100, 2000000)
                if day < split_date else Bar("AAA", day, 50, 50, 50, 50, 1000000))
        self.market.events = [Action("AAA", split_date, "split", 2)]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions["AAA"], 100)
        self.assertTrue(all(row["equity"] == 5000 for row in self.records.rows["equity"]))

    def test_missing_split_action_stops_accounting(self):
        split_date = self.market.dates[1]
        for day in self.market.sessions:
            self.market.prices[(day, "AAA")] = (Bar("AAA", day, 50, 50, 50, 100, 1000000)
                if day < split_date else Bar("AAA", day, 50, 50, 50, 50, 1000000))
        with self.assertRaisesRegex(BacktestDataError, "Unexplained split"):
            self.run_engine()

    def test_vrus_zero_target_is_preserved_through_a_real_split_without_false_stop(self):
        split_day = self.market.dates[0]
        for day in self.market.sessions:
            self.market.prices[(day, "AAA")] = (
                Bar("AAA", day, 65.765, 65.765, 65.765, 131.53, 1000000)
                if day < split_day else
                Bar("AAA", day, 65.33, 65.33, 65.33, 65.33, 1000000))
        self.market.events = [Action("AAA", split_day, "split", 2)]
        portfolio = self.run_engine(config=replace(self.config, initial_capital=100))
        self.assertEqual(self.records.rows["targets"][0]["target_quantity"], 0)
        self.assertEqual(portfolio.cash, 100)
        self.assertFalse(portfolio.positions)
        self.assertFalse(self.records.rows["orders"])
        self.assertFalse(self.records.rows["actions"])
        self.assertTrue(all(row["equity"] == 100 for row in self.records.rows["equity"]))

    def test_positive_pending_target_receives_split_before_first_purchase(self):
        split_day = self.market.dates[0]
        for day in self.market.sessions:
            self.market.prices[(day, "AAA")] = Bar("AAA", day, 50, 50, 50,
                                                   100 if day < split_day else 50, 1000000)
        self.market.events = [Action("AAA", split_day, "split", 2)]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(100)})
        self.assertEqual(portfolio.cash, 0)
        self.assertEqual(self.records.rows["orders"][0]["quantity"], 100)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], 5000)

    def run_month_end_split_exit(self, include_split):
        self.market.sessions = [date(2020, 1, 29), date(2020, 1, 30), date(2020, 1, 31),
                                date(2020, 2, 3), date(2020, 2, 4)]
        self.market.dates = self.market.sessions[1:]
        split_day = date(2020, 2, 3)
        self.market.benchmark = {day: Bar("SPY", day, 100, 100, 100, 100, 1)
                                 for day in self.market.sessions}
        self.market.prices = {(day, "AAA"): Bar("AAA", day, 50, 50, 50,
                                               100 if day < split_day else 50, 1000000)
                              for day in self.market.sessions}
        self.market.events = [Action("AAA", split_day, "split", 2)] if include_split else []
        class ExitSignal:
            def candidates(self, market, asof):
                return FixedSignal().candidates(market, asof) if asof < date(2020, 1, 31) else []
        config = replace(self.config, start=self.market.dates[0], end=self.market.dates[-1])
        return simulate(self.market, config, ExitSignal(), EqualWeight(1), ZeroFees(), [], self.records.emit)

    def test_held_position_with_zero_exit_target_still_processes_split(self):
        portfolio = self.run_month_end_split_exit(include_split=True)
        self.assertFalse(portfolio.positions)
        self.assertEqual(portfolio.cash, 5000)
        sale = next(row for row in self.records.rows["orders"] if row["side"] == "sell")
        self.assertEqual(sale["date"], date(2020, 2, 3))
        self.assertEqual(sale["quantity"], 100)
        self.assertEqual(sale["fill_price"], 50)

    def test_held_position_with_zero_exit_target_still_rejects_missing_split(self):
        with self.assertRaisesRegex(BacktestDataError, "Unexplained split-factor change"):
            self.run_month_end_split_exit(include_split=False)

    def mnst_precision_prices(self, actual_split=1):
        """MNST's failing July 8/9 observations with optional synthetic split."""
        change_day = self.market.dates[1]
        for day in self.market.sessions:
            self.market.prices[(day, "AAA")] = (
                Bar("AAA", day, 0.116, 0.116, 0.116, 22.25, 1000000)
                if day < change_day else
                Bar("AAA", day, 0.107, 0.107, 0.107, 20.6 / actual_split, 1000000))
        return change_day

    def test_mnst_split_precision_range_contains_no_split(self):
        day = self.mnst_precision_prices()
        previous = self.market.prices[(self.market.previous_session(day), "AAA")]
        current = self.market.prices[(day, "AAA")]
        self.assertAlmostEqual(previous.factor / current.factor, 0.9962964512889185)
        lower, upper = split_ratio_bounds(previous, current, 0.001)
        self.assertLess(lower, 1)
        self.assertGreater(upper, 1)

    def test_mnst_rounding_preserves_shares_cash_and_raw_marks(self):
        day = self.mnst_precision_prices()
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(224)})
        self.assertEqual(portfolio.cash, 16)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], Decimal("4630.4"))
        diagnostics = [row for row in self.records.rows["actions"] if row["action"] == "split_factor_rounding"]
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["date"], day)
        self.assertEqual(diagnostics[0]["ratio"], 1)
        self.assertEqual(diagnostics[0]["cash"], 0)
        self.assertFalse(any(row["action"] == "split" for row in self.records.rows["actions"]))

    def test_supplied_split_with_rounded_quotes_applies_once(self):
        day = self.mnst_precision_prices(actual_split=2)
        self.market.events = [Action("AAA", day, "split", 2)]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(448)})
        self.assertEqual(portfolio.cash, 16)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], Decimal("4630.4"))
        self.assertEqual(len([row for row in self.records.rows["actions"] if row["action"] == "split"]), 1)

    def test_supplied_reverse_split_with_rounded_quotes_is_preserved(self):
        day = self.mnst_precision_prices(actual_split=0.5)
        self.market.events = [Action("AAA", day, "split", 0.5)]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(112)})
        self.assertEqual(portfolio.cash, 16)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], Decimal("4630.4"))

    def test_missing_real_split_is_not_inferred_from_rounded_quotes(self):
        self.mnst_precision_prices(actual_split=2)
        with self.assertRaisesRegex(BacktestDataError, "Unexplained split-factor change.*action ratio 1"):
            self.run_engine()
        self.assertFalse(any(row["action"] == "split" for row in self.records.rows["actions"]))

    def test_wrong_supplied_split_still_fails_with_precision_bounds(self):
        day = self.mnst_precision_prices(actual_split=2)
        self.market.events = [Action("AAA", day, "split", 3)]
        with self.assertRaisesRegex(BacktestDataError, "Unexplained split-factor change.*action ratio 3"):
            self.run_engine()

    def test_finer_split_precision_does_not_hide_a_factor_mismatch(self):
        self.mnst_precision_prices()
        with self.assertRaisesRegex(BacktestDataError, "Unexplained split-factor change"):
            self.run_engine(config=replace(self.config, source_price_tick=0.000001))

    def test_split_check_stops_when_source_precision_cannot_bound_prices(self):
        previous = Bar("AAA", self.market.dates[0], 0.0004, 0.0004, 0.0004, 1, 1)
        current = Bar("AAA", self.market.dates[1], 0.0004, 0.0004, 0.0004, 1, 1)
        with self.assertRaisesRegex(BacktestDataError, "precision is insufficient"):
            split_ratio_bounds(previous, current, 0.001)

    def test_dividend_is_cash_once_with_configured_withholding(self):
        ex_date = self.market.dates[1]
        for day in self.market.sessions:
            if day >= ex_date:
                self.market.prices[(day, "AAA")] = Bar("AAA", day, 99, 99, 100, 99, 1000000)
        self.market.events = [Action("AAA", ex_date, "dividend", 1)]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.cash, 35)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], 4985)
        self.assertEqual(len([row for row in self.records.rows["actions"] if "dividend" in row["action"]]), 1)

    def test_buy_on_ex_date_does_not_receive_previous_holder_dividend(self):
        ex_date = self.market.dates[0]
        for day in self.market.sessions:
            if day >= ex_date:
                self.market.prices[(day, "AAA")] = Bar("AAA", day, 99, 99, 100, 99, 1000000)
        self.market.events = [Action("AAA", ex_date, "dividend", 1)]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.cash, 50)
        self.assertFalse(self.records.rows["actions"])

    def tsco_precision_prices(self, adjusted_close=0.677):
        """The failing TSCO observations, relabelled into the synthetic market."""
        change_day = self.market.dates[1]
        for day in self.market.sessions:
            self.market.prices[(day, "AAA")] = (
                Bar("AAA", day, 0.814, 0.814, 0.653, 65.11, 1000000)
                if day < change_day else
                Bar("AAA", day, 0.843, 0.843, adjusted_close, 67.42, 1000000))
        return change_day

    def test_tsco_rounding_range_contains_zero_distribution(self):
        day = self.tsco_precision_prices()
        previous = self.market.prices[(self.market.previous_session(day), "AAA")]
        current = self.market.prices[(day, "AAA")]
        self.assertAlmostEqual(distribution_per_raw_share(previous, current), 0.07336261692089421)
        lower, upper = distribution_bounds_per_raw_share(previous, current, 0.001)
        self.assertLess(lower, 0)
        self.assertGreater(upper, 0)

    def test_tsco_rounding_does_not_create_cash_or_stop_raw_accounting(self):
        day = self.tsco_precision_prices()
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(76)})
        self.assertEqual(portfolio.cash, Decimal("51.64"))
        self.assertEqual(self.records.rows["equity"][-1]["equity"], Decimal("5175.56"))
        diagnostics = [row for row in self.records.rows["actions"] if row["action"] == "adjusted_price_rounding"]
        self.assertEqual(len(diagnostics), 1)
        self.assertEqual(diagnostics[0]["date"], day)
        self.assertEqual(diagnostics[0]["cash"], 0)

    def test_missing_distribution_larger_than_precision_range_still_stops(self):
        self.tsco_precision_prices(adjusted_close=0.687)
        with self.assertRaisesRegex(BacktestDataError, "Unexplained adjusted-price distribution.*source-rounding range"):
            self.run_engine()

    def test_negative_adjustment_inconsistency_beyond_precision_also_stops(self):
        self.tsco_precision_prices(adjusted_close=0.667)
        with self.assertRaisesRegex(BacktestDataError, "Unexplained adjusted-price distribution"):
            self.run_engine()

    def test_small_missing_distribution_is_detected_when_prices_resolve_it(self):
        for day in self.market.dates[1:]:
            self.market.prices[(day, "AAA")] = Bar("AAA", day, 99.95, 99.95, 100, 99.95, 1000000)
        with self.assertRaisesRegex(BacktestDataError, "Unexplained adjusted-price distribution"):
            self.run_engine()

    def test_dividend_reconciliation_includes_source_price_rounding(self):
        from shiny_alpha.backtest.models import Portfolio
        from shiny_alpha.execution.corporate_actions import credit_dividends
        day = self.market.dates[1]
        previous = Bar("AAA", self.market.dates[0], 0.814, 0.814, 0.653, 65.11, 1)
        current = Bar("AAA", day, 0.807, 0.807, 0.653, 64.61, 1)
        self.assertGreater(abs(distribution_per_raw_share(previous, current) - 0.5), 0.02)
        portfolio = Portfolio(Decimal(0), {"AAA": Decimal(10)})
        credit_dividends(portfolio, {"AAA": (Decimal(10), 0.5)}, {"AAA": previous},
                         {"AAA": current}, self.config, day, self.records.emit)
        self.assertEqual(portfolio.cash, Decimal("3.5"))
        self.assertEqual(self.records.rows["actions"][-1]["basis"], "raw_validated")

    def test_precision_does_not_choose_between_ambiguous_dividend_units(self):
        from shiny_alpha.backtest.models import Portfolio
        from shiny_alpha.execution.corporate_actions import credit_dividends
        day = self.tsco_precision_prices()
        previous = self.market.prices[(self.market.previous_session(day), "AAA")]
        current = self.market.prices[(day, "AAA")]
        portfolio = Portfolio(Decimal(0), {"AAA": Decimal(10)})
        with self.assertRaisesRegex(BacktestDataError, "Ambiguous dividend units"):
            credit_dividends(portfolio, {"AAA": (Decimal(10), 0.001)}, {"AAA": previous},
                             {"AAA": current}, self.config, day, self.records.emit)
        self.assertEqual(portfolio.cash, 0)

    def test_finer_configured_precision_does_not_mask_a_mismatch(self):
        self.tsco_precision_prices()
        with self.assertRaisesRegex(BacktestDataError, "Unexplained adjusted-price distribution"):
            self.run_engine(config=replace(self.config, source_price_tick=0.000001))

    def test_invalid_source_precision_is_rejected(self):
        for tick in (0, -0.001, float("nan"), float("inf")):
            with self.subTest(tick=tick), self.assertRaises(ValueError):
                replace(self.config, source_price_tick=tick)

    def test_prices_below_rounding_resolution_stop_validation(self):
        previous = Bar("AAA", self.market.dates[0], 0.0004, 0.0004, 0.0004, 1, 1)
        current = Bar("AAA", self.market.dates[1], 0.0004, 0.0004, 0.0004, 1, 1)
        with self.assertRaisesRegex(BacktestDataError, "precision is insufficient"):
            distribution_bounds_per_raw_share(previous, current, 0.001)

    def test_sale_on_ex_date_retains_previous_holder_entitlement(self):
        # Engine scheduling is tested separately; this directly checks the entitlement snapshot.
        from shiny_alpha.backtest.models import Portfolio, RebalancePlan
        from shiny_alpha.execution.corporate_actions import before_open, credit_dividends
        day = self.market.dates[1]
        portfolio = Portfolio(Decimal(0), {"AAA": Decimal(10)})
        plan = RebalancePlan(self.market.dates[0], {"AAA": Decimal(0)}, [], {})
        _, entitlement, _ = before_open(portfolio, plan, [Action("AAA", day, "dividend", 1)], day, self.records.emit)
        portfolio.positions = {}  # Sold after entitlement was established.
        credit_dividends(portfolio, entitlement,
                         {"AAA": Bar("AAA", self.market.dates[0], 100, 100, 100, 100, 1)},
                         {"AAA": Bar("AAA", day, 99, 99, 100, 99, 1)}, self.config, day, self.records.emit)
        self.assertEqual(portfolio.cash, 7)

    def test_cash_acquisition_needs_no_invented_terminal_price(self):
        exit_day = self.market.dates[1]
        self.market.events = [Action("AAA", exit_day, "acquisitioncash", 110), Action("AAA", exit_day, "delisted")]
        for day in self.market.dates[2:]:
            self.market.prices.pop((day, "AAA"))
        portfolio = self.run_engine()
        self.assertEqual(portfolio.cash, 5500)
        self.assertFalse(portfolio.positions)

    def test_cash_and_stock_acquisition_consideration_are_additive(self):
        exit_day = self.market.dates[1]
        self.market.events = [Action("AAA", exit_day, "acquisitioncash", 10),
                              Action("AAA", exit_day, "acquisitionstock", 0.5, "ACQ")]
        for day in self.market.dates[2:]:
            self.market.prices.pop((day, "AAA"))
            self.market.prices[(day, "ACQ")] = Bar("ACQ", day, 200, 200, 200, 200, 1000000)
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"ACQ": Decimal(25)})
        self.assertEqual(portfolio.cash, 500)
        self.assertEqual(self.records.rows["equity"][-1]["equity"], 5500)

    def test_unresolved_delisting_stops_instead_of_using_last_price(self):
        self.market.events = [Action("AAA", self.market.dates[1], "delisted")]
        with self.assertRaisesRegex(BacktestDataError, "Unresolved delisting"):
            self.run_engine()

    def test_terminal_security_is_not_newly_bought_on_its_effective_exit_date(self):
        source_last_trade = self.market.previous_session(self.market.dates[0])
        self.market.events = [Action("AAA", source_last_trade, "acquisitioncash", None)]
        portfolio = self.run_engine()
        self.assertFalse(portfolio.positions)
        self.assertEqual(portfolio.cash, 5000)

    def test_target_relationship_uses_share_terms_and_preserves_last_trade_session(self):
        last_trade = self.market.dates[1]
        self.market.events = [Action("AAA", last_trade, "acquisitionby", 1920.5, "ACQ"),
                              Action("AAA", last_trade, "acquisitionstock", 0.9, "ACQ"),
                              Action("AAA", last_trade, "delisted", 1920.5)]
        for day in self.market.dates[2:]:
            self.market.prices.pop((day, "AAA"))
            self.market.prices[(day, "ACQ")] = Bar("ACQ", day, 100, 100, 100, 100, 1000000)
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"ACQ": Decimal(45)})
        self.assertEqual(portfolio.cash, 0)
        last_trade_holdings = [row for row in self.records.rows["holdings"] if row["date"] == last_trade]
        self.assertEqual(last_trade_holdings[0]["ticker"], "AAA")
        receipt = next(row for row in self.records.rows["actions"] if row["action"] == "acquisitionstock")
        self.assertEqual(receipt["date"], self.market.dates[2])
        self.assertEqual(receipt["event_date"], last_trade)

    def test_acquirer_relationship_does_not_liquidate_the_acquirer(self):
        self.market.events = [Action("AAA", self.market.dates[1], "acquisitionof", 1920.5, "OTHER")]
        portfolio = self.run_engine()
        self.assertEqual(portfolio.positions, {"AAA": Decimal(50)})
        self.assertEqual(portfolio.cash, 0)
        self.assertTrue(all(row["cash"] == 0 for row in self.records.rows["actions"]))

    def test_target_relationship_without_consideration_still_stops(self):
        self.market.events = [Action("AAA", self.market.dates[1], "acquisitionby", 1920.5, "ACQ")]
        with self.assertRaisesRegex(BacktestDataError, "Unresolved delisting/outcome"):
            self.run_engine()
        self.assertFalse(any(row.get("cash", 0) for row in self.records.rows["actions"]))

    def test_recipient_relationship_is_not_a_linked_economic_event(self):
        from shiny_alpha.backtest.models import Portfolio
        from shiny_alpha.execution.corporate_actions import before_open
        day = self.market.dates[2]
        last_trade = self.market.dates[1]
        portfolio = Portfolio(Decimal(0), {"AAA": Decimal(10), "ACQ": Decimal(5)})
        before_open(portfolio, None, [Action("AAA", last_trade, "acquisitionby", 1920.5, "ACQ"),
                    Action("AAA", last_trade, "acquisitionstock", 0.9, "ACQ"),
                    Action("ACQ", last_trade, "acquisitionof", 1920.5, "AAA")], day, self.records.emit)
        self.assertEqual(portfolio.positions, {"ACQ": Decimal(14)})
        self.assertEqual(portfolio.cash, 0)

    def test_recipient_split_is_detected_before_an_unordered_conversion(self):
        last_trade = self.market.dates[1]
        effective = self.market.dates[2]
        self.market.events = [Action("AAA", last_trade, "acquisitionstock", 0.9, "ACQ"),
                              Action("ACQ", effective, "split", 2)]
        with self.assertRaisesRegex(BacktestDataError, "linked corporate actions"):
            self.run_engine()

    def test_unknown_acquisition_types_are_not_blanket_ignored(self):
        self.market.events = [Action("AAA", self.market.dates[1], "acquisition_unknown", 100)]
        with self.assertRaisesRegex(BacktestDataError, "Unsupported held action"):
            self.run_engine()

    def test_sourced_zero_cash_outcome_can_record_bankruptcy(self):
        day = self.market.dates[1]
        self.market.events = [Action("AAA", day, "delisted")]
        self.run_engine(overrides=[Action("AAA", day, "manual_cash_exit", 0, reason="Synthetic verified zero recovery")])
        result = performance(self.records.rows["equity"], 5000)
        self.assertEqual(result["strategy_estimated_after_costs"]["total_return"], -1)
        self.assertEqual(result["strategy_estimated_after_costs"]["max_drawdown"], -1)

    def test_missing_held_price_is_not_forward_filled(self):
        self.market.prices.pop((self.market.dates[1], "AAA"))
        with self.assertRaisesRegex(BacktestDataError, "Missing held price"):
            self.run_engine()

    def test_spinoff_value_is_not_misclassified_as_cash(self):
        self.market.events = [Action("AAA", self.market.dates[1], "spinoffdividend", 5)]
        with self.assertRaisesRegex(BacktestDataError, "distinct receiving security"):
            self.run_engine()

    def test_fee_profile_separates_buy_sell_charges_and_caps(self):
        fees = MoomooMalaysiaFees()
        buy = fees.quote("buy", Decimal(10), Decimal(100))
        sell = fees.quote("sell", Decimal(10), Decimal(100))
        self.assertEqual(buy.total, Decimal("2.55"))
        self.assertEqual(sell.total, Decimal("2.59"))
        self.assertEqual(fees.quote("sell", Decimal("1000000"), Decimal(100)).components["taf"], Decimal("9.79"))
        self.assertEqual(fees.quote("buy", Decimal(100), Decimal("0.01")).components["settlement"], Decimal("0.01"))

    def test_fractional_only_corporate_action_exit_uses_fractional_fee_rules(self):
        quote = MoomooMalaysiaFees().quote("sell", Decimal("0.5"), Decimal(100))
        self.assertEqual(quote.total, Decimal("0.77"))
        for name in ("commission", "settlement", "sec", "taf"):
            self.assertEqual(quote.components[name], 0)

    def test_settlement_notional_cap_is_not_broken_by_rounding_a_penny_stock_exit(self):
        quote = MoomooMalaysiaFees().quote("sell", Decimal(1), Decimal("0.05"))
        self.assertEqual(quote.components["settlement"], Decimal("0.0005"))

    def test_slippage_reduces_cash_by_the_correct_direction(self):
        self.run_engine(config=replace(self.config, cash_reserve=0.02, slippage_bps=10))
        fill = self.records.rows["orders"][0]
        self.assertEqual(fill["fill_price"], Decimal("100.100"))
        self.assertGreater(fill["slippage_cost"], 0)
        self.assertGreaterEqual(fill["cash_after"], 0)

    def test_allocators_differ_when_the_cap_permits_it(self):
        candidates = [Candidate("A", "1", 1, 10, 0.1, 1e7), Candidate("B", "2", 0.5, 10, 0.2, 1e7)]
        context = AllocationContext(date(2020, 1, 1), None)
        self.assertEqual(EqualWeight(0.8).weights(candidates, context), {"A": 0.5, "B": 0.5})
        inverse = InverseVolatility(0.8).weights(candidates, context)
        self.assertAlmostEqual(inverse["A"], 2 / 3)
        self.assertAlmostEqual(inverse["B"], 1 / 3)
        capped = InverseVolatility(0.6).weights(candidates, context)
        self.assertAlmostEqual(capped["A"], 0.6)
        self.assertAlmostEqual(sum(capped.values()), 1)

    def test_infeasible_full_investment_keeps_cash_instead_of_breaking_caps(self):
        candidates = [Candidate("A", "1", 1, 10, 0.1, 1e7)]
        self.assertEqual(EqualWeight(0.1).weights(candidates, None), {"A": 0.1})

    def test_month_anchors_and_schedules_do_not_rebalance_at_sample_end(self):
        self.assertEqual(shift_months(date(2020, 3, 31), -1), date(2020, 2, 29))
        self.assertEqual(shift_months(date(2021, 1, 31), -12), date(2020, 1, 31))
        self.assertTrue(scheduled_decision(date(2020, 1, 31), date(2020, 2, 3), "monthly"))
        self.assertFalse(scheduled_decision(date(2020, 1, 17), None, "monthly"))
        self.assertTrue(scheduled_decision(date(2020, 1, 3), date(2020, 1, 6), "weekly"))

    def test_metrics_include_the_initial_fee_drawdown(self):
        rows = [{"date": date(2020, 1, 2), "equity": 990, "benchmark_equity": 1000},
                {"date": date(2020, 1, 3), "equity": 990, "benchmark_equity": 1000}]
        result = performance(rows, 1000)["strategy_estimated_after_costs"]
        self.assertAlmostEqual(result["total_return"], -0.01)
        self.assertAlmostEqual(result["max_drawdown"], -0.01)


if __name__ == "__main__":
    unittest.main()

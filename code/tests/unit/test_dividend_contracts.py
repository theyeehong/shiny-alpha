from datetime import date
from decimal import Decimal
import unittest

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.models import Bar, Portfolio, BacktestDataError
from shiny_alpha.data.providers.contracts import dividend_basis_for_provider
from shiny_alpha.execution.corporate_actions import credit_dividends


class DividendContractTests(unittest.TestCase):
    def setUp(self):
        self.previous = Bar("EOG", date(2001,1,11), 12.312, 11.908, 7.859, 47.63, 4666000)
        self.current = Bar("EOG", date(2001,1,12), 11.875, 11.703, 7.729, 46.81, 6850000)
        self.portfolio = Portfolio(Decimal(0), {"EOG": Decimal(10)})
        self.rows = []

    def credit(self, value=.00875, basis=None, config=None):
        credit_dividends(self.portfolio, {"EOG": (Decimal(10), value)}, {"EOG": self.previous},
            {"EOG": self.current}, config or BacktestConfig(), self.current.date,
            lambda channel, row: self.rows.append(row), source_basis=basis)

    def test_declared_sharadar_units_resolve_eog_without_weakening_reconciliation(self):
        self.credit(basis=dividend_basis_for_provider("sharadar_direct"))
        self.assertEqual(self.rows[0]["basis"], "split_adjusted_source_validated")
        self.assertAlmostEqual(float(self.rows[0]["gross_dividend"]), .35, places=4)
        self.assertAlmostEqual(float(self.portfolio.cash), .245, places=4)

    def test_unknown_source_retains_ambiguity_guard(self):
        self.assertIsNone(dividend_basis_for_provider("unknown"))
        with self.assertRaisesRegex(BacktestDataError, "Ambiguous dividend units"):
            self.credit()

    def test_declared_units_do_not_fall_back_when_source_amount_is_inconsistent(self):
        with self.assertRaisesRegex(BacktestDataError, "units/adjustment mismatch"):
            self.credit(value=5, basis="split_adjusted")
        self.assertEqual(self.portfolio.cash, 0)

    def test_explicit_configuration_still_overrides_provider_units(self):
        self.credit(basis="split_adjusted", config=BacktestConfig(dividend_basis="raw"))
        self.assertEqual(self.rows[0]["basis"], "raw_configured")
        self.assertEqual(self.rows[0]["gross_dividend"], Decimal("0.08750"))

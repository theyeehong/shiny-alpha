"""Small markets with independently hand-calculated cash flows. No provider access."""
import csv
from datetime import date
from decimal import Decimal
import json
from math import sqrt
from pathlib import Path
import tempfile
import unittest

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.models import Action, Bar
from shiny_alpha.backtest.overnight import simulate_overnight
from shiny_alpha.execution.fees.base import FeeQuote
from shiny_alpha.execution.fees.moomoo_malaysia import MoomooMalaysiaFees
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.portfolio.construction.inverse_volatility import InverseVolatility
from shiny_alpha.reporting.analysis import load_backtest_report
from shiny_alpha.reporting.backtest import ResultWriter
from shiny_alpha.reporting.price_returns import calculate_overnight_prices
from shiny_alpha.research.accounting import reconcile_ledgers
from shiny_alpha.research.fixed_notional import fixed_performance, pnl_points
from shiny_alpha.research.metrics import performance
from shiny_alpha.signals.overnight import OvernightSignal
from shiny_alpha.signals.base import Candidate
from tests.fixtures.backtest_market import MemoryMarket, ZeroFees


class DollarPerFill:
    def quote(self, side, quantity, price):
        return FeeQuote({"platform": Decimal(1)})


def synthetic_market():
    market = MemoryMarket()
    market.sessions = [date(2020, 1, 29), date(2020, 1, 30), date(2020, 1, 31),
                       date(2020, 2, 3), date(2020, 2, 4)]
    market.dates = market.sessions[1:]
    market.benchmark = {day: Bar("SPY", day, 100, 100, 100, 100, 10000)
                        for day in market.sessions}
    # On Jan 30 a raw $100 share is $50 in split-adjusted units.
    quotes = [(50, 50, 100), (60, 40, 40), (30, 50, 50), (55, 90, 90)]
    market.prices = {(day, "AAA"): Bar("AAA", day, op, close, close, raw, 10000)
                     for day, (op, close, raw) in zip(market.dates, quotes)}
    market.events = [Action("AAA", market.dates[1], "split", 2)]
    return market


class BacktestMathOracle(unittest.TestCase):
    def run_saved_case(self, market, mode, slippage=100, fees=None):
        capital = 1000 if mode == "fixed_notional" else 5000
        config = BacktestConfig(start=market.dates[0], end=market.dates[-1],
                                strategy="overnight", universe="funds", tickers=("AAA",),
                                rebalance="daily", holdings=1, max_weight=1, cash_reserve=0,
                                initial_capital=capital, sizing_mode=mode, slippage_bps=slippage)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        manifest = {"status": "complete", "execution_model": "close_to_open",
                    "configuration": config.to_dict()}
        (folder / "manifest.json").write_text(json.dumps(manifest))
        writer = ResultWriter(folder)
        try:
            simulate_overnight(market, config, OvernightSignal(config), EqualWeight(1),
                               fees or DollarPerFill(), [], writer.emit, source_dividend_basis="split_adjusted")
        finally:
            writer.close()
        metrics = (fixed_performance(writer.equity, capital, 1000, writer.funding)
                   if mode == "fixed_notional" else performance(writer.equity, capital))
        metrics["trading"] = {key: float(value) for key, value in writer.totals.items()}
        (folder / "metrics.json").write_text(json.dumps(metrics))
        audit = json.loads(reconcile_ledgers(folder, capital).read_text())
        self.assertEqual(audit["status"], "passed", audit["errors"])
        return load_backtest_report(folder)

    def assert_fill_tape(self, data, quantities, cash_after):
        with (data.folder / "orders.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([r["status"] for r in rows], ["filled"] * 6)
        self.assertEqual([(r["side"], r["execution_session"]) for r in rows],
                         [("buy", "close"), ("sell", "open")] * 3)
        for field, expected in [
            ("quantity", quantities), ("cash_after", cash_after),
            ("fill_price", ["101", "59.4", "40.4", "29.7", "50.5", "54.45"]),
        ]:
            with self.subTest(field=field):
                self.assertEqual([Decimal(r[field]) for r in rows], list(map(Decimal, expected)))

    def test_compound_trades_marks_and_calendar(self):
        data = self.run_saved_case(synthetic_market(), "compound")
        # First buy: 49 x $101 + $1 leaves $50. The split creates 98 saleable shares.
        self.assert_fill_tape(data, [49, 98, 145, 145, 85, 85],
                              ["50", "5870.2", "11.2", "4316.7", "23.2", "4650.45"])
        self.assertEqual([r["equity"] for r in data.equity], [4950, 5811.2, 4273.2, 4650.45])
        metrics = data.metrics["strategy_estimated_after_costs"]
        self.assertAlmostEqual(metrics["total_return"], -349.55 / 5000)
        self.assertAlmostEqual(metrics["max_drawdown"], 4273.2 / 5811.2 - 1)
        self.assertAlmostEqual(data.monthly[2020, 2]["equity"], 4650.45 / 5811.2 - 1)
        self.assertEqual(data.metrics["benchmark_gross_total_return"]["total_return"], 0)

    def test_fixed_notional_funding_and_reported_profit(self):
        data = self.run_saved_case(synthetic_market(), "fixed_notional")
        self.assert_fill_tape(data, [9, 18, 24, 24, 19, 19],
                              ["90", "1158.2", "29.4", "741.2", "39.5", "1073.05"])
        self.assertEqual([r["amount"] for r in data.funding], [-158.2, 258.8])
        self.assertEqual([r["equity"] for r in data.equity], [990, 989.4, 989.5, 1073.05])
        # Closing cash $1,073.05 + $158.20 withdrawn - $258.80 deposited - $1,000.
        fixed = data.metrics["fixed_notional"]
        self.assertAlmostEqual(fixed["net_pnl_usd"], -27.55)
        self.assertAlmostEqual(fixed["max_pnl_drawdown_usd"], -258.7)
        self.assertAlmostEqual(data.monthly[2020, 2]["equity"], (-258.7 + 83.55) / 1000)
        for row, expected in zip(pnl_points(data), [-10, 157.6, -258.7, 83.55]):
            self.assertAlmostEqual(row["daily_pnl"], expected)
        self.assertEqual(data.metrics["trading"]["fees_usd"], 6)

    def test_price_calendar_across_split_and_month_boundary(self):
        market = synthetic_market()
        weights = {day: {"AAA": 1} for day in market.dates[:-1]}
        quotes = {(ticker, day): (bar.open, bar.close)
                  for (day, ticker), bar in market.prices.items()}
        series = calculate_overnight_prices(market.dates, weights, quotes)
        # 60/50, 30/40, 55/50. The Friday-to-Monday loss belongs to February.
        self.assertAlmostEqual(series.monthly[2020, 1], .20)
        self.assertAlmostEqual(series.monthly[2020, 2], -.175)
        self.assertAlmostEqual(series.annual[2020], -.01)

    def test_profitable_price_move_with_negative_cash_profit(self):
        market = synthetic_market()
        market.events = []
        for day in market.dates:
            market.prices[day, "AAA"] = Bar("AAA", day, 100.10, 100, 100, 100, 10000)
        data = self.run_saved_case(market, "fixed_notional", slippage=0)
        # Each night 9 shares gain 10 cents each. Two $1 fees leave a $1.10 loss.
        self.assertAlmostEqual(data.metrics["fixed_notional"]["net_pnl_usd"], -3.30)
        quotes = {("AAA", day): (100.10, 100) for day in market.dates}
        series = calculate_overnight_prices(market.dates, {day: {"AAA": 1} for day in market.dates[:-1]}, quotes)
        self.assertAlmostEqual(series.annual[2020], .003003001)

    def test_broker_fee_components_for_one_thousand_dollar_trade(self):
        # Explicit scenario: USD/MYR 4.50, stamp RM5 -> $1.12,
        # SST 8% of $1.29 -> $0.11. Ten shares incur $0.03 settlement.
        model = MoomooMalaysiaFees(usd_myr=4.5)
        expected = {"commission": ".30", "platform": ".99", "settlement": ".03",
                    "stamp": "1.12", "sst": ".11", "sec": "0", "taf": "0", "cat": "0"}
        for side, total in [("buy", "2.55"), ("sell", "2.59")]:
            with self.subTest(side=side):
                quote = model.quote(side, 10, 100)
                components = dict(expected)
                if side == "sell":
                    components.update(sec=".03", taf=".01")
                self.assertEqual(quote.components, {k: Decimal(v) for k, v in components.items()})
                self.assertEqual(quote.total, Decimal(total))

    def test_dividend_ex_date_exit_and_withholding(self):
        market = synthetic_market()
        ex_date = market.dates[1]
        market.events = [Action("AAA", ex_date, "dividend", 2)]
        for day in market.dates:
            price = 100 if day < ex_date else 98
            market.prices[day, "AAA"] = Bar("AAA", day, price, price, 98, price, 10000)
        data = self.run_saved_case(market, "fixed_notional", slippage=0, fees=ZeroFees())
        # Ten entering shares lose $20 at the ex-date open. Dividend $20 less $6 tax.
        trading = data.metrics["trading"]
        self.assertEqual(trading["gross_dividends_usd"], 20)
        self.assertEqual(trading["withholding_usd"], 6)
        self.assertAlmostEqual(data.metrics["fixed_notional"]["net_pnl_usd"], -6)

    def test_risk_statistics_from_two_known_returns(self):
        rows = [{"date": date(2020, 1, 2), "equity": 110, "benchmark_equity": 100},
                {"date": date(2020, 1, 3), "equity": 104.5, "benchmark_equity": 100}]
        result = performance(rows, 100)["strategy_estimated_after_costs"]
        # +10% then -5%. Sample variance = 2 x 0.075 squared.
        volatility = sqrt(2 * .075 ** 2 * 252)
        self.assertAlmostEqual(result["total_return"], .045)
        self.assertAlmostEqual(result["max_drawdown"], -.05)
        self.assertAlmostEqual(result["annualized_volatility"], volatility)
        self.assertAlmostEqual(result["sharpe_risk_free_zero"], .025 * 252 / volatility)

    def test_allocation_caps_redistribute_by_relative_weight(self):
        basket = [Candidate(name, name, 1, 100, vol, None)
                  for name, vol in [("A", .10), ("B", .20), ("C", .40)]]
        # Inverse risk ratio 4:2:1. Cap A at 50%, split the rest 2:1.
        weights = InverseVolatility(.50).weights(basket, None)
        for ticker, expected in [("A", .5), ("B", 1/3), ("C", 1/6)]:
            self.assertAlmostEqual(weights[ticker], expected)
        equal = EqualWeight(.25).weights(basket, None)
        self.assertEqual(equal, {"A": .25, "B": .25, "C": .25})
        self.assertEqual(1 - sum(equal.values()), .25)

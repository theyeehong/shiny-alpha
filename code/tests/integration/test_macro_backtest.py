from contextlib import redirect_stdout
import csv
from dataclasses import replace
from datetime import date
import importlib.util
from io import StringIO
import json
from math import exp
from pathlib import Path
import tempfile
import unittest

from shiny_alpha.backtest.sizing import run_sizing_backtests
from shiny_alpha.backtest.run import run_backtest
from shiny_alpha.data.fred_pipeline import fred_pipeline
from shiny_alpha.execution.frozen import freeze_strategy, plan_strategy
from shiny_alpha.interfaces.cli import main
from shiny_alpha.reporting.analysis import load_backtest_report
from shiny_alpha.reporting.capital_growth import load_growth_context
from shiny_alpha.reporting.trade_analysis import analyze_trades, monthly_macro_decisions, monthly_portfolio
from shiny_alpha.reporting.trade_context import cash_policy_label, entry_decisions
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import RUN_ID
from tests.integration.test_fred_pipeline import LocalFred


class RisingFred(LocalFred):
    def pages(self, series, start, end):
        for page in super().pages(series, start, end):
            for row in page["observations"]:
                if series == "GS10":
                    row["value"] = {"2019-03-01": "2", "2019-04-01": "3.3"}.get(row["date"], "5")
                    continue
                if series == "GS3M":
                    continue
                day = date.fromisoformat(row["date"])
                month = (day.year - 1988) * 12 + day.month
                row["value"] = str(month / 30 if series == "FEDFUNDS" else 100 * exp((month / 400) ** 2))
            yield page


class CreditFred(RisingFred):
    def pages(self, series, start, end):
        if series != "BAA":
            yield from super().pages(series, start, end)
            return
        for page in LocalFred.pages(self, series, start, end):
            rows = page["observations"]
            for row in rows[:]:
                month = row["date"]
                row["value"] = {"2019-01-01": "5.50", "2019-02-01": "10",
                                "2019-03-01": "2.20", "2019-04-01": "."}.get(month, "6")
                if month == "2019-02-01":
                    rows.append({**row, "realtime_start": "2019-03-29", "value": "5.10"})
                    row["realtime_end"] = "2019-03-28"
            yield page


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research]")
class MacroBacktestTests(unittest.TestCase):
    def test_arima_backtest_and_frozen_plan_use_shipped_settings(self):
        with tempfile.TemporaryDirectory() as work:
            paths, _, _, _, config = prepare_backtest(Path(work), sectors=("Technology", "Utilities"))
            fred = fred_pipeline(paths, client=RisingFred(), as_of=date(2019, 7, 15), emit=lambda _: None)
            profiles = paths.code / "configs/macro"
            profiles.mkdir(parents=True)
            shipped = Path(__file__).resolve().parents[2] / "configs/macro/arima.toml"
            profile = profiles / shipped.name
            profile.write_bytes(shipped.read_bytes())
            exp = paths.code / "momentum.toml"
            exp.write_text(f'[backtest]\nstart = {config.start}\nend = {config.end}\nlookback_months = 3\n'
                           f'holdings = 1\nmax_weight = 1.0\nfee_config = "{config.fee_config}"\n', encoding="utf-8")
            args = ["--project-root", str(paths.root), "backtest", RUN_ID, "--experiment", str(exp),
                    "--strategy", "momentum", "--universe", "all", "--allocation", "equal_weight",
                    "--macro-regime", "arima", "--sizing", "compound", "--fred-snapshot", fred.parent.name,
                    "--no-pdf", "--no-telegram"]
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(args), 0, output.getvalue())
            saved, = (paths.data / "experiments/backtests" / RUN_ID).glob("*/manifest.json")
            report = load_backtest_report(saved.parent)
            settings = {"macro_arima_rate_order": [1, 1, 1], "macro_arima_rate_window_months": 120,
                        "macro_arima_inflation_order": [1, 0, 0], "macro_arima_inflation_window_months": 240,
                        "macro_horizon_months": 3, "macro_percentile": 0.65}
            self.assertEqual({key: report.manifest["configuration"][key] for key in settings}, settings)
            self.assertNotIn("macro_ridge_penalty", report.manifest["configuration"])
            day = date(2019, 4, 30)
            decision = entry_decisions(report.decisions)[day]
            self.assertEqual(decision["macro_cutoff"], "2019-04-29")
            self.assertEqual(decision["macro_target_month"], "2019-07-01")
            self.assertEqual(decision["macro_mode"], "arima")
            self.assertEqual(decision["macro_rate_training_rows"], "120")
            self.assertEqual(decision["macro_inflation_training_rows"], "240")
            self.assertEqual({r["ticker"] for r in report.targets}, {"OLD"})
            self.assertEqual(load_growth_context(paths, report).rate_caption, "Saved ARIMA forecasts")
            monthly = monthly_macro_decisions(monthly_portfolio(report), report.decisions)
            self.assertTrue(monthly)
            self.assertEqual({row["macro_mode"] for row in monthly.values()}, {"arima"})

            frozen = freeze_strategy(paths, "arima-v1", str(saved.parent))
            pinned = json.loads(frozen.read_text(encoding="utf-8"))["configuration"]
            self.assertEqual({key: pinned[key] for key in settings}, settings)
            profile.write_text("[macro]\nmacro_horizon_months = 8\n", encoding="utf-8")
            plan = plan_strategy(paths, "arima-v1", RUN_ID, day, fred_snapshot=fred.parent.name)
            draft = json.loads(plan.read_text(encoding="utf-8"))["decision"]
            self.assertEqual(draft["macro_target_month"], decision["macro_target_month"])
            self.assertEqual(draft["macro_mode"], "arima")

    def test_credit_overlay_uses_available_vintages_and_skips_incomplete_windows(self):
        with tempfile.TemporaryDirectory() as work:
            paths, _, _, _, config = prepare_backtest(Path(work))
            fred = fred_pipeline(paths, client=CreditFred(), as_of=date(2019, 7, 15),
                                 include_credit_spread=True, emit=lambda _: None)
            profiles = paths.code / "configs/macro"
            profiles.mkdir(parents=True)
            shipped = Path(__file__).resolve().parents[2] / "configs/macro"
            for name in ("yield_curve_cash.toml", "credit_spread_cash.toml"):
                (profiles / name).write_bytes((shipped / name).read_bytes())
            exp = paths.code / "momentum.toml"
            exp.write_text(
                f'[backtest]\nstart = {config.start}\nend = {config.end}\nlookback_months = 3\n'
                f'holdings = 1\nmax_weight = 1.0\nfee_config = "{config.fee_config}"\n',
                encoding="utf-8",
            )
            args = ["--project-root", str(paths.root), "backtest", RUN_ID, "--experiment", str(exp),
                    "--strategy", "momentum", "--universe", "all", "--allocation", "equal_weight",
                    "--sizing", "compound", "--cash-policy", "yield_curve_credit", "--fred-snapshot",
                    fred.parent.name, "--no-pdf", "--no-telegram"]
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(main(args), 0, output.getvalue())
            saved, = (paths.data / "experiments/backtests" / RUN_ID).glob("*/manifest.json")
            data = load_backtest_report(saved.parent)
            self.assertEqual(data.manifest["configuration"]["credit_spread_percentiles"], [0.8, 0.95])
            decisions = entry_decisions(data.decisions)
            march = decisions[date(2019, 3, 29)]
            self.assertEqual(march["credit_spread_month"], "2019-02-01")
            self.assertEqual(march["cash_signal_cutoff"], "2019-03-28")
            self.assertEqual(float(march["credit_spread"]), 5)
            self.assertEqual(float(march["credit_spread_upper_cutoff"]), 1)
            self.assertEqual(int(march["credit_spread_history_months"]), 120)
            self.assertEqual(float(march["yield_curve_cash_target"]), .02)
            self.assertEqual(float(march["cash_target"]), .30)
            self.assertIn("Credit 5.00 pp", cash_policy_label(march))
            targets = [r for r in data.targets if r["decision_date"] == date(2019, 3, 29)]
            self.assertTrue(targets)
            for row in targets:
                self.assertEqual(row["target_quantity"], int(
                    float(march["decision_equity"]) * .7 / float(row["decision_close"])))
            self.assertEqual(decisions[date(2019, 4, 30)]["credit_spread_risk"], "low")
            self.assertEqual(float(decisions[date(2019, 4, 30)]["cash_target"]), .30)
            preview = data.manifest["next_rebalance"]
            self.assertEqual(preview["credit_spread_status"], "incomplete_history")
            self.assertEqual(preview["cash_target"], preview["yield_curve_cash_target"])
            self.assertIn("Credit overlay unavailable", (saved.parent / "report.md").read_text())

    def test_yield_curve_cash_resizes_at_next_open_and_reports_both_decisions(self):
        with tempfile.TemporaryDirectory() as work:
            paths, _, _, _, config = prepare_backtest(Path(work), sectors=("Technology", "Utilities"))
            fred = fred_pipeline(paths, client=RisingFred(), as_of=date(2019, 7, 15), emit=lambda _: None)
            profiles = paths.code / "configs/macro"
            profiles.mkdir(parents=True)
            shipped = Path(__file__).resolve().parents[2] / "configs/macro/yield_curve_cash.toml"
            (profiles / shipped.name).write_bytes(shipped.read_bytes())
            exp = paths.code / "momentum.toml"
            exp.write_text(
                f'[backtest]\nstart = {config.start}\nend = {config.end}\nlookback_months = 3\n'
                f'holdings = 1\nmax_weight = 1.0\nfee_config = "{config.fee_config}"\n',
                encoding="utf-8",
            )
            args = ["--project-root", str(paths.root), "backtest", RUN_ID, "--experiment", str(exp),
                    "--strategy", "momentum", "--universe", "all", "--allocation", "equal_weight",
                    "--sizing", "compound", "--cash-policy", "yield_curve", "--fred-snapshot", fred.parent.name,
                    "--no-pdf", "--no-telegram"]
            with redirect_stdout(StringIO()):
                self.assertEqual(main(args), 0)
            saved, = (paths.data / "experiments/backtests" / RUN_ID).glob("*/manifest.json")
            data = load_backtest_report(saved.parent)
            self.assertEqual(data.manifest["fred_snapshot"], fred.parent.name)
            self.assertEqual(data.manifest["configuration"]["yield_curve_cash_targets"], [0.02, 0.15, 0.3])
            decisions = entry_decisions(data.decisions)
            april = decisions[date(2019, 4, 30)]
            self.assertEqual(april["yield_curve_month"], "2019-03-01")
            self.assertEqual(april["yield_curve_target_month"], "2020-03-01")
            self.assertEqual(april["cash_signal_cutoff"], "2019-04-29")
            self.assertAlmostEqual(float(april["recession_probability"]), 0.5529, places=4)
            self.assertEqual(float(april["cash_target"]), 0.30)
            self.assertEqual(float(decisions[date(2019, 3, 29)]["cash_target"]), 0.02)
            self.assertEqual(float(decisions[date(2019, 5, 31)]["cash_target"]), 0.15)
            fills = [r for r in data.orders if r["status"] == "filled" and r["date"] == date(2019, 5, 1)]
            self.assertTrue(any(row["side"] == "sell" for row in fills))
            targets = [r for r in data.targets if r["decision_date"] == date(2019, 4, 30)]
            self.assertTrue(any(r["target_quantity"] == int(
                float(april["decision_equity"]) * .7 / float(r["decision_close"])) for r in targets))
            closed = analyze_trades(data).closed_trades
            trade = next(row for row in closed if row.sell_date == date(2019, 5, 1))
            self.assertIn("Cash target 2.00%", cash_policy_label(decisions[trade.buy_decision_date]))
            self.assertIn("Cash target 30.00%", cash_policy_label(decisions[trade.sell_decision_date]))

            context = load_growth_context(paths, data)
            march, april = date(2019, 3, 29), date(2019, 4, 30)
            self.assertEqual(context.rate_caption, "Published observations")
            self.assertEqual(context.spread_caption, "Spread used by the saved cash policy")
            self.assertEqual(context.snapshot.snapshot, fred.parent.name)
            self.assertEqual(context.spread[april], -1)
            self.assertAlmostEqual(context.rate[march], ((2019 - 1988) * 12 + 2) / 30)
            observed = load_growth_context(paths, replace(data, decisions=[]))
            self.assertEqual(observed.spread_caption, "Published Treasury yield spread")
            self.assertEqual((observed.spread[march], observed.spread[april]), (2, -1))

    def test_sharadar_sector_intersection_and_vintage_provenance(self):
        with tempfile.TemporaryDirectory() as work:
            paths, _, _, _, config = prepare_backtest(Path(work), sectors=("Technology", "Utilities"))
            fred = fred_pipeline(paths, client=RisingFred(), as_of=date(2019, 7, 15), emit=lambda _: None)
            config = replace(config, strategy="composite_momentum", lookback_months=(3, 6), macro_regime="ridge")
            result = run_sizing_backtests(paths, RUN_ID, config, sizing="both", generate_pdf=False,
                                          emit=lambda _: None)
            reports = json.loads((result.parent / "sizing_comparison.json").read_text())["runs"]
            for run in reports.values():
                folder = result.parent.parent / run
                manifest = json.loads((folder / "manifest.json").read_text())
                self.assertEqual(manifest["status"], "complete", manifest.get("error"))
                self.assertEqual(manifest["fred_snapshot"], fred.parent.name)
                with (folder / "decisions.csv").open(newline="") as file:
                    decisions = list(csv.DictReader(file))
                with (folder / "targets.csv").open(newline="") as file:
                    targets = list(csv.DictReader(file))
                self.assertTrue(decisions and targets)
                self.assertEqual({row["macro_regime"] for row in decisions}, {"defensive"})
                self.assertTrue(all(row["macro_cutoff"] < row["decision_date"] for row in decisions))
                self.assertEqual({row["ticker"] for row in targets}, {"OLD"})

            reversal = replace(config, strategy="reversal", lookback_months=12,
                               rebalance="weekly", macro_regime="observed")
            result = run_backtest(paths, RUN_ID, reversal, fred_snapshot=fred.parent.name,
                                  generate_pdf=False, emit=lambda _: None)
            manifest = json.loads(result.read_text())
            self.assertEqual(manifest["status"], "complete", manifest.get("error"))
            with (result.parent / "decisions.csv").open(newline="") as file:
                decisions = list(csv.DictReader(file))
            self.assertIn("observed", {row["macro_mode"] for row in decisions})
            self.assertTrue(any(row["macro_decision_date"] < row["decision_date"] for row in decisions))
            with (result.parent / "targets.csv").open(newline="") as file:
                self.assertEqual({row["ticker"] for row in csv.DictReader(file)}, {"OLD"})

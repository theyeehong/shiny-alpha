"""Corruption detection and controlled accounting, independent of profitability."""

import csv
from dataclasses import asdict, replace
from datetime import date
from decimal import Decimal
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.core.observability import runtime_provenance, RunProfiler, failure_diagnostic
from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.core.settings import ProcessingSettings, configuration_warnings
from shiny_alpha.data.ingestion import checksum
from shiny_alpha.execution.fees.moomoo_malaysia import MoomooMalaysiaFees
from shiny_alpha.execution.manual import prepare_orders, reconcile_positions
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.reporting.backtest import ResultWriter
from shiny_alpha.research.accounting import reconcile_ledgers
from shiny_alpha.research.controls import run_controls, control_case, ControlSignal
from shiny_alpha.research.experiments import annotate_run, read_annotations, compare_runs
from tests.fixtures.report_run import saved_report_run


class SystemIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="system with spaces ")
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name) / "project"
        (root / "code").mkdir(parents=True)
        (root / "data").mkdir()
        self.paths = ProjectPaths.discover(root)

    def control(self, name="flat_buy_and_hold"):
        folder = self.paths.data / name
        folder.mkdir()
        market, config, fees, _, _, _ = control_case(name)
        writer = ResultWriter(folder)
        simulate(market, config, ControlSignal(), EqualWeight(1), fees, [], writer.emit)
        writer.close()
        return folder

    def edit_csv(self, file, change):
        with file.open(newline="") as stream:
            reader = csv.DictReader(stream)
            fields, rows = reader.fieldnames, list(reader)
        change(rows)
        with file.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

    def test_nine_hand_calculated_controls_pass_without_vendor_data(self):
        report = json.loads(run_controls(self.paths, emit=lambda _: None).read_text())
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(len(report["cases"]), 9)

    def test_replay_detects_cash_corruption_even_when_equity_adds_up(self):
        folder = self.control()
        def change(rows):
            rows[1]["cash"] = "1"
            rows[1]["equity"] = "1001"
        self.edit_csv(folder / "equity.csv", change)
        report = json.loads(reconcile_ledgers(folder, 1000).read_text())
        self.assertEqual(report["status"], "failed")
        self.assertIn("Closing cash", report["errors"][0])

    def test_replay_detects_share_corruption_hidden_by_offsetting_price(self):
        folder = self.control()
        def change(rows):
            rows[1].update(quantity="20", raw_close="50")  # Market value still $1000.
        self.edit_csv(folder / "holdings.csv", change)
        report = json.loads(reconcile_ledgers(folder, 1000).read_text())
        self.assertEqual(report["status"], "failed")
        self.assertIn("closing shares", report["errors"][0])

    def test_replay_detects_fee_component_corruption_and_keeps_primary_files(self):
        folder = self.control("fees_and_slippage")
        self.edit_csv(folder / "orders.csv", lambda rows: rows[0].update(fee_commission="3"))
        before = checksum(folder / "orders.csv")
        result = json.loads(reconcile_ledgers(folder, 1000).read_text())
        self.assertEqual(result["status"], "failed")
        self.assertIn("Fee component", result["errors"][0])
        self.assertEqual(before, checksum(folder / "orders.csv"))

    def test_processing_precedence_and_configuration_diagnostics(self):
        runtime = self.paths.code / "configs/runtime.toml"
        runtime.parent.mkdir()
        runtime.write_text('[processing]\nmemory_limit="512MB"\nthreads=2\n')
        experiment = self.paths.code / "experiment.toml"
        experiment.write_text('[backtest]\nthreads=3\n')
        config = BacktestConfig.load(experiment, ProcessingSettings.load(self.paths))
        self.assertEqual((config.memory_limit, config.threads), ("512MB", 3))
        warnings = configuration_warnings(replace(config, holdings=5, max_weight=.2, allocation="inverse_volatility", rebalance="weekly"))
        self.assertTrue(any("force equal" in warning for warning in warnings))
        self.assertTrue(any("month-end" in warning for warning in warnings))

    def test_provenance_changes_with_code_and_profiler_records_failure_stage(self):
        source = self.paths.code / "src/example.py"
        source.parent.mkdir()
        source.write_text("version=1")
        before = runtime_provenance(self.paths)
        source.write_text("version=2")
        self.assertNotEqual(before["code_sha256"], runtime_provenance(self.paths)["code_sha256"])
        profiler = RunProfiler()
        try:
            with profiler.stage("some_stage"):
                raise ValueError("example")
        except ValueError:
            pass
        report = profiler.finish()
        self.assertEqual(report["stages"][0]["status"], "failed")
        self.assertGreaterEqual(report["stages"][0]["seconds"], 0)
        from shiny_alpha.backtest.models import BacktestDataError
        diag = failure_diagnostic(BacktestDataError("Unsupported held action for GGP on 2010-11-10: spinoff"), "simulation")
        self.assertEqual((diag["kind"], diag["ticker"]), ("data", "GGP"))
        self.assertIn("2010-11-10", diag["diagnostic_sql"][0])

    def test_simulation_timings_aggregate_repeated_steps_without_counting_children_twice(self):
        profiler = RunProfiler()
        with patch("shiny_alpha.core.observability.time.perf_counter",
                   side_effect=(100, 101, 103, 106, 109, 110, 112, 114)):
            with profiler.stage("simulation"):
                with profiler.simulation_step("trade_planning"):
                    with profiler.simulation_step("ledger_writes"):
                        pass
                with profiler.simulation_step("trade_planning"):
                    pass
        breakdown = profiler.finish()["simulation_breakdown"]
        self.assertEqual(breakdown, {
            "seconds": 14,
            "steps": [{"step": "trade_planning", "seconds": 7, "calls": 2},
                      {"step": "ledger_writes", "seconds": 3, "calls": 1}],
            "unattributed_seconds": 4,
        })

    def test_annotations_preserve_manifest_and_comparison_reports_settings(self):
        paths, first = saved_report_run(self.paths.root / "reports")
        digest = checksum(first / "manifest.json")
        annotate_run(first, name="Baseline", tags=["control"], notes="Review costs")
        self.assertEqual(checksum(first / "manifest.json"), digest)
        self.assertEqual(read_annotations(first)["name"], "Baseline")
        second = first.parent / "second"
        shutil.copytree(first, second)
        manifest = json.loads((second / "manifest.json").read_text())
        manifest["configuration"]["rebalance"] = "weekly"
        (second / "manifest.json").write_text(json.dumps(manifest))
        result = compare_runs([first, second])
        self.assertEqual(result["configuration_differences"]["rebalance"], ["monthly", "weekly"])
        self.assertIsNone(result["same_recorded_code"])
        with self.assertRaises(ValueError):
            annotate_run(first, tags=["invalid tag"])

    def manual_fixture(self):
        config = replace(BacktestConfig(), max_weight=1, cash_reserve=0, slippage_bps=0, fee_config="fees.toml")
        values = {key: 4.5 if key == "usd_myr" else 0 for key in asdict(MoomooMalaysiaFees())}
        (self.paths.code / "fees.toml").write_text("[fees]\n" + "\n".join(f"{key}={value}" for key, value in values.items()))
        def write(name, fields, rows):
            file = self.paths.code / name
            with file.open("w", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(fields)
                writer.writerows(rows)
            return file
        held = write("held.csv", ["date", "ticker", "quantity"], [["2026-11-20", "AAA", 5], ["2026-11-20", "OLD", 1]])
        targets = write("targets.csv", ["date", "ticker", "target_quantity"], [["2026-11-20", "AAA", 7]])
        quotes = write("quotes.csv", ["date", "ticker", "price"], [["2026-11-20", "AAA", 100], ["2026-11-20", "OLD", 10]])
        return config, held, targets, quotes

    def test_manual_drafts_reuse_identical_inputs_and_never_liquidate_omitted_holdings(self):
        config, held, targets, quotes = self.manual_fixture()
        values = dict(holdings_file=held, targets_file=targets, quotes_file=quotes,
                      cash="500", asof=date(2026, 11, 20), config=config)
        first = prepare_orders(self.paths, **values)
        self.assertEqual(prepare_orders(self.paths, **values), first)
        with (first.parent / "orders.csv").open() as stream:
            orders = list(csv.DictReader(stream))
        self.assertEqual([(row["ticker"], row["side"], row["quantity"]) for row in orders], [("AAA", "buy", "2")])
        self.assertEqual(orders[0]["status"], "draft_not_submitted")
        self.assertEqual(Decimal(json.loads(first.read_text())["estimated_cash_after_accepted_drafts"]), 300)
        self.assertFalse(any(row["ticker"] == "OLD" for row in orders))

    def test_manual_inputs_reject_stale_quotes_and_reconciliation_reports_differences(self):
        config, held, targets, quotes = self.manual_fixture()
        self.edit_csv(quotes, lambda rows: rows[0].update(date="2026-11-19"))
        with self.assertRaisesRegex(ValueError, "Stale/future"):
            prepare_orders(self.paths, holdings_file=held, targets_file=targets, quotes_file=quotes,
                           cash=500, asof=date(2026, 11, 20), config=config)
        report_file = reconcile_positions(self.paths, expected_file=held, actual_file=held,
                            expected_cash=500, actual_cash=499, asof=date(2026, 11, 20))
        report = json.loads(report_file.read_text())
        self.assertEqual(report["status"], "mismatched")
        self.assertEqual(Decimal(report["cash_difference"]), -1)


if __name__ == "__main__":
    unittest.main()

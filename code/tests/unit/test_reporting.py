import csv
from datetime import date
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout

from shiny_alpha.data.ingestion import write_json
from shiny_alpha.interfaces.cli import main
from shiny_alpha.reporting.analysis import INPUTS, file_hash, load_backtest_report, select_backtest
from shiny_alpha.reporting.pdf import create_backtest_pdf
from tests.fixtures.report_run import SNAPSHOT, RUN, saved_report_run


class ReportingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny report ")
        self.addCleanup(self.temporary.cleanup)
        self.paths, self.folder = saved_report_run(Path(self.temporary.name) / "project with spaces")

    def test_initial_fees_are_in_first_month_and_calendar_returns_compound(self):
        data = load_backtest_report(self.folder)
        self.assertAlmostEqual(data.monthly[(2019, 12)]["equity"], -.02)
        self.assertAlmostEqual(data.monthly[(2020, 1)]["equity"], 4800 / 4900 - 1)
        compounded = (1 + data.annual[2019]["equity"]) * (1 + data.annual[2020]["equity"]) - 1
        self.assertAlmostEqual(compounded, -.04)
        self.assertAlmostEqual(data.drawdowns["equity"][0], -.02)

    def test_fee_exposure_and_cash_tail_diagnostics_reconcile(self):
        data = load_backtest_report(self.folder)
        self.assertEqual(data.diagnostics["fee_components"], {"commission": 120, "platform": 80,
            "settlement": 0, "sec": 0, "taf": 0, "cat": 0, "stamp": 0, "sst": 0})
        self.assertEqual(data.diagnostics["cash_only_since"], date(2020, 1, 2))
        self.assertEqual(data.diagnostics["last_fill"], date(2020, 1, 2))
        self.assertEqual(data.diagnostics["zero_targets"], 1)
        self.assertEqual(data.diagnostics["last_zero_targets"], 1)
        self.assertAlmostEqual(data.diagnostics["average_invested_fraction"], (4800 / 4900) / 2)

    def test_failed_and_live_runs_are_not_selected_as_latest_completed(self):
        for name, status in (("newer-failed", "failed"), ("newer-live", "in_progress")):
            target = self.folder.parent / name
            target.mkdir()
            write_json(target / "manifest.json", {"status": status, "created_at": "2099-01-01"})
        self.assertEqual(select_backtest(self.paths, SNAPSHOT), self.folder)
        with self.assertRaisesRegex(ValueError, "completed run"):
            load_backtest_report(self.folder.parent / "newer-failed")

    def test_path_traversal_ids_are_rejected(self):
        for snapshot, run in (("../other", RUN), (SNAPSHOT, "../other"), (SNAPSHOT, "..")):
            with self.subTest(snapshot=snapshot, run=run), self.assertRaises(ValueError):
                select_backtest(self.paths, snapshot, run)

    def test_changed_saved_metrics_are_rejected(self):
        path = self.folder / "metrics.json"
        metrics = json.loads(path.read_text())
        metrics["strategy_estimated_after_costs"]["total_return"] = 99
        write_json(path, metrics)
        with self.assertRaisesRegex(ValueError, "does not reconcile"):
            load_backtest_report(self.folder)

    def test_changed_cash_is_rejected_instead_of_graphed(self):
        path = self.folder / "equity.csv"
        source = path.read_text()
        path.write_text(source.replace("2019-12-30,100,", "2019-12-30,200,"))
        with self.assertRaisesRegex(ValueError, "cash plus positions"):
            load_backtest_report(self.folder)

    @unittest.skipUnless(importlib.util.find_spec("reportlab"), 'Install .[reports] for PDF generation tests')
    def test_pdf_cli_never_reads_credentials_and_preserves_saved_inputs(self):
        before = {name: file_hash(self.folder / name) for name in INPUTS}
        output = Path(self.temporary.name) / "report with spaces.pdf"
        with patch("shiny_alpha.interfaces.cli.load_env", side_effect=AssertionError("No credentials allowed")), redirect_stdout(io.StringIO()) as log:
            result = main(["--project-root", str(self.paths.root), "report", SNAPSHOT, "--run", RUN, "--output", str(output)])
        self.assertEqual(result, 0, log.getvalue())
        self.assertTrue(output.read_bytes().startswith(b"%PDF-"))
        self.assertTrue(output.with_name("report with spaces_trades.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertTrue(output.with_name("report with spaces_timing.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertIn("report%20with%20spaces.pdf", log.getvalue())
        provenance = json.loads(output.with_suffix(".provenance.json").read_text())
        self.assertEqual(provenance["input_sha256"], before)
        self.assertEqual(provenance["pdf_sha256"], file_hash(output))
        self.assertEqual({name: file_hash(self.folder / name) for name in INPUTS}, before)

    def test_non_pdf_output_cannot_overwrite_saved_metrics(self):
        before = file_hash(self.folder / "metrics.json")
        with self.assertRaisesRegex(ValueError, ".pdf extension"):
            create_backtest_pdf(self.paths, SNAPSHOT, RUN, self.folder / "metrics.json", emit=lambda line: None)
        self.assertEqual(file_hash(self.folder / "metrics.json"), before)

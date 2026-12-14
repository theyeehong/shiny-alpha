from dataclasses import replace
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from shiny_alpha.backtest.run import run_backtest
from shiny_alpha.data.ingestion import write_json
from shiny_alpha.interfaces.cli import main
from shiny_alpha.reporting.analysis import file_hash
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import RUN_ID


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research] for backtest integration tests")
class AutomaticPdfTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny auto pdf ")
        self.addCleanup(self.temporary.cleanup)
        self.paths, _, _, self.checks, self.config = prepare_backtest(Path(self.temporary.name) / "project with spaces")
        self.config = replace(self.config, end=self.config.start.replace(day=6))

    @unittest.skipUnless(importlib.util.find_spec("reportlab"), "Install .[reports] for automatic PDF tests")
    def test_complete_backtest_automatically_generates_pdf_with_final_manifest_hash(self):
        path = run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None)
        self.assertEqual(json.loads(path.read_text())["status"], "complete")
        pdf = path.parent / "backtest_report.pdf"
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
        self.assertTrue((path.parent / "backtest_trades.pdf").read_bytes().startswith(b"%PDF-"))
        timing = path.parent / "backtest_timing.pdf"
        self.assertTrue(timing.read_bytes().startswith(b"%PDF-"))
        timing_sources = json.loads(timing.with_suffix(".provenance.json").read_text())["input_sha256"]
        self.assertEqual(timing_sources["profile.json"], file_hash(path.parent / "profile.json"))
        provenance = json.loads(pdf.with_suffix(".provenance.json").read_text())
        self.assertEqual(provenance["experiment_id"], path.parent.name)
        self.assertEqual(provenance["input_sha256"]["manifest.json"], file_hash(path))
        self.assertEqual(provenance["pdf_sha256"], file_hash(pdf))

    def test_missing_pdf_dependency_is_reported_before_a_simulation_starts(self):
        with patch("shiny_alpha.reporting.pdf.ensure_pdf_support", side_effect=RuntimeError("Install .[reports]")), patch(
            "shiny_alpha.backtest.run.simulate", side_effect=AssertionError("Simulation must not start")
        ):
            with self.assertRaisesRegex(RuntimeError, "reports"):
                run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None)
        folder = self.paths.data / "experiments/backtests" / RUN_ID
        self.assertFalse(folder.exists())

    def test_no_pdf_cli_runs_without_pdf_dependency_checks(self):
        config = self.paths.code / "short.toml"
        config.write_text('[backtest]\nstart=2019-03-01\nend=2019-03-06\nholdings=2\nmax_weight=1\n'
                          'memory_limit="512MB"\nthreads=1\nfee_config="configs/brokers/synthetic_zero.toml"\n')
        with patch("shiny_alpha.reporting.pdf.ensure_pdf_support", side_effect=AssertionError("PDF disabled")), patch(
            "shiny_alpha.reporting.pdf.create_backtest_pdf", side_effect=AssertionError("PDF disabled")
        ), redirect_stdout(io.StringIO()):
            result = main(["--project-root", str(self.paths.root), "backtest", RUN_ID, "--experiment", str(config),
                           "--universe", "all", "--strategy", "momentum", "--allocation", "equal_weight", "--no-pdf", "--no-dashboard"])
        self.assertEqual(result, 0)
        manifests = list((self.paths.data / "experiments/backtests" / RUN_ID).glob("*/manifest.json"))
        self.assertEqual(len(manifests), 1)
        self.assertFalse((manifests[0].parent / "backtest_report.pdf").exists())
        self.assertFalse((manifests[0].parent / "backtest_trades.pdf").exists())
        self.assertFalse((manifests[0].parent / "backtest_timing.pdf").exists())

    @unittest.skipUnless(importlib.util.find_spec("reportlab"), "Install .[reports] for paired PDF tests")
    def test_both_sizing_runs_deliver_separate_performance_and_trade_reports(self):
        config = self.paths.code / "short.toml"
        config.write_text('[backtest]\nstrategy="rsi"\nstart=2019-03-01\nend=2019-03-06\nholdings=2\nmax_weight=1\nrebalance="daily"\n'
                          'memory_limit="512MB"\nthreads=1\nfee_config="configs/brokers/synthetic_zero.toml"\n')
        args = ["--project-root", str(self.paths.root), "backtest", RUN_ID, "--experiment", str(config),
                "--universe", "all", "--strategy", "rsi", "--allocation", "equal_weight", "--sizing", "both"]
        with patch("shiny_alpha.interfaces.cli.TelegramSettings.from_environment", return_value=object()), patch(
            "shiny_alpha.interfaces.cli.send_backtest_pdfs"
        ) as send, redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(args), 0)
        send.assert_called_once()
        files = dict(send.call_args.args[1])
        self.assertEqual(list(files),
                         ["backtest_compound.pdf", "backtest_fixed_notional.pdf",
                          "backtest_compound_trades.pdf", "backtest_fixed_notional_trades.pdf",
                          "backtest_timing.pdf"])
        self.assertIn("--sizing both", send.call_args.kwargs["command"])
        for path in files.values():
            self.assertTrue(path.read_bytes().startswith(b"%PDF-"))
        compound, fixed = files["backtest_compound.pdf"].parent, files["backtest_fixed_notional.pdf"].parent
        self.assertNotEqual(compound, fixed)
        for mode, folder in (("compound", compound), ("fixed_notional", fixed)):
            trade_pdf = files[f"backtest_{mode}_trades.pdf"]
            self.assertEqual(trade_pdf, folder / "backtest_trades.pdf")
            trade_provenance = json.loads(trade_pdf.with_suffix(".provenance.json").read_text())
            self.assertEqual(trade_provenance["input_sha256"]["orders.csv"], file_hash(folder / "orders.csv"))
            self.assertEqual(trade_provenance["experiment_id"], folder.name)
        self.assertEqual(stdout.getvalue().splitlines(), [self.paths.get_display_uri(compound)])
        timing_provenance = json.loads(files["backtest_timing.pdf"].with_suffix(".provenance.json").read_text())
        hashes = timing_provenance["input_sha256"]
        self.assertEqual(hashes["profile.json"], file_hash(compound / "profile.json"))
        self.assertEqual(hashes[f"../{fixed.name}/profile.json"], file_hash(fixed / "profile.json"))

    @unittest.skipUnless(importlib.util.find_spec("reportlab"), "Install .[reports] for automatic PDF tests")
    def test_failed_backtest_does_not_publish_performance_pdf(self):
        report = json.loads(self.checks.read_text())
        report["status"] = "failed"
        write_json(self.checks, report)
        with patch("shiny_alpha.reporting.pdf.create_backtest_pdf", side_effect=AssertionError("No PDF for failed runs")):
            path = run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None)
        self.assertEqual(json.loads(path.read_text())["status"], "failed")
        self.assertFalse((path.parent / "backtest_report.pdf").exists())

    @unittest.skipUnless(importlib.util.find_spec("reportlab"), "Install .[reports] for automatic PDF tests")
    def test_pdf_failure_retains_completed_backtest_and_provides_retry_command(self):
        with patch("shiny_alpha.reporting.pdf.create_backtest_pdf", side_effect=RuntimeError("Synthetic render failure")):
            with self.assertRaisesRegex(RuntimeError, "Backtest saved as complete.*shiny-alpha report"):
                run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None)
        manifests = list((self.paths.data / "experiments/backtests" / RUN_ID).glob("*/manifest.json"))
        self.assertEqual(len(manifests), 1)
        manifest = json.loads(manifests[0].read_text())
        self.assertEqual(manifest["status"], "complete")
        self.assertTrue((manifests[0].parent / "metrics.json").is_file())
        self.assertNotIn("error", manifest)

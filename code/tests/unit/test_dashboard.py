from datetime import date
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout

from shiny_alpha.dashboard.data import index_runs, equity_points
from shiny_alpha.interfaces.cli import main
from shiny_alpha.reporting.analysis import load_backtest_report
from tests.fixtures.report_run import saved_report_run, SNAPSHOT, RUN


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny dashboard ")
        self.addCleanup(self.temporary.cleanup)
        self.paths, self.folder = saved_report_run(Path(self.temporary.name) / "project")

    def test_library_discovers_failed_runs_but_the_reader_refuses_performance(self):
        failed = self.folder.parent / "failed-run"
        failed.mkdir()
        (failed / "manifest.json").write_text(json.dumps({"status": "failed", "created_at": "2021-01-01", "error": "synthetic stop"}))
        runs, errors = index_runs(self.paths)
        self.assertEqual(len(runs), 2)
        self.assertFalse(errors)
        self.assertEqual(runs[0].run, "failed-run")
        with self.assertRaisesRegex(ValueError, "completed run"):
            load_backtest_report(failed)

    def test_date_filters_preserve_source_values_and_initial_anchor_is_explicit(self):
        data = load_backtest_report(self.folder)
        rows = equity_points(data, date(2020,1,2), date(2020,1,3), anchor=True)
        self.assertEqual([row["equity"] for row in rows], [4800,4800])
        full = equity_points(data, anchor=True)
        self.assertEqual(full[0]["equity"], 5000)
        self.assertLess(full[0]["date"], data.equity[0]["date"])

    def test_backtest_cli_prints_only_the_run_folder_and_leaves_dashboard_closed(self):
        experiment = self.paths.code / "example.toml"
        experiment.write_text("[backtest]\n")
        arguments = ["--project-root", str(self.paths.root), "backtest", SNAPSHOT,
            "--experiment", str(experiment), "--universe", "all", "--strategy", "momentum", "--allocation", "equal_weight"]
        with patch("shiny_alpha.dashboard.launcher.ensure_dashboard_support", side_effect=AssertionError("Manual only")), patch(
            "shiny_alpha.dashboard.launcher.launch_dashboard", side_effect=AssertionError("Manual only")
        ), patch("shiny_alpha.backtest.run.run_backtest", return_value=self.folder / "manifest.json"), patch(
            "shiny_alpha.interfaces.cli.load_env", side_effect=AssertionError("No credentials")
        ), patch("shiny_alpha.reporting.pdf.ensure_pdf_support"), patch(
            "shiny_alpha.reporting.pdf.create_backtest_pdfs"
        ), patch("shiny_alpha.interfaces.cli.TelegramSettings.from_environment", return_value=None), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(arguments), 0)
        self.assertEqual(output.getvalue().splitlines(), [self.paths.get_display_uri(self.folder)])
        with patch("shiny_alpha.dashboard.launcher.ensure_dashboard_support", side_effect=AssertionError("Disabled")), patch(
            "shiny_alpha.dashboard.launcher.launch_dashboard", side_effect=AssertionError("Disabled")
        ), patch("shiny_alpha.backtest.run.run_backtest", return_value=self.folder / "manifest.json"), patch(
            "shiny_alpha.reporting.pdf.ensure_pdf_support"
        ), patch("shiny_alpha.reporting.pdf.create_backtest_pdfs"):
            self.assertEqual(main([*arguments, "--no-dashboard"]), 0)

    def test_failed_backtest_does_not_auto_open_dashboard(self):
        manifest = self.folder / "manifest.json"
        record = json.loads(manifest.read_text())
        record["status"] = "failed"
        manifest.write_text(json.dumps(record))
        experiment = self.paths.code / "example.toml"
        experiment.write_text("[backtest]\n")
        with patch("shiny_alpha.dashboard.launcher.ensure_dashboard_support"), patch(
            "shiny_alpha.dashboard.launcher.launch_dashboard", side_effect=AssertionError("No failed-run performance")
        ), patch("shiny_alpha.backtest.run.run_backtest", return_value=manifest), patch(
            "shiny_alpha.reporting.pdf.ensure_pdf_support"
        ):
            result = main(["--project-root", str(self.paths.root), "backtest", SNAPSHOT, "--experiment", str(experiment),
                "--universe", "all", "--strategy", "momentum", "--allocation", "equal_weight"])
        self.assertEqual(result, 1)

    @unittest.skipUnless(importlib.util.find_spec("plotly"), "Install .[dashboard] for chart tests")
    def test_hover_values_and_drawdowns_use_actual_saved_values(self):
        from shiny_alpha.dashboard.figures import equity_figure, drawdown_figure, monthly_figure, comparison_figure
        data = load_backtest_report(self.folder)
        figure = equity_figure(data)
        self.assertEqual(list(figure.data[0].y), [5000,4900,4900,4800,4800])
        self.assertIn("customdata[0]", figure.data[0].hovertemplate)
        late_drawdown = drawdown_figure(data, date(2020,1,2), date(2020,1,3))
        self.assertAlmostEqual(late_drawdown.data[0].y[0], -.04)
        data.monthly[(2019,12)]["equity"] = -.5
        heatmap = monthly_figure(data)
        self.assertEqual(heatmap.data[0].z[0][11], -.5)
        self.assertEqual(heatmap.data[0].zmin, -.15)
        comparison = comparison_figure([data])
        self.assertEqual(comparison.data[0].y[0], 100)
        self.assertEqual(comparison.data[0].customdata[-1][0], 4800)

    @unittest.skipUnless(importlib.util.find_spec("psutil"), "Install .[dashboard] for launcher tests")
    def test_stop_refuses_unowned_or_recycled_process_identifiers(self):
        import psutil
        from shiny_alpha.dashboard.launcher import stop_dashboard
        process = psutil.Process(os.getpid())
        folder = self.paths.data / "cache/dashboard"
        folder.mkdir(parents=True)
        state = {"pid": process.pid, "create_time": process.create_time(), "root": str(self.paths.root.resolve()),
            "platform": __import__("sys").platform, "instance_id": "not-this-process", "entrypoint": "not-this-script"}
        (folder / "server.json").write_text(json.dumps(state))
        with patch.object(psutil.Process, "terminate", side_effect=AssertionError("Never stop an unowned process")):
            self.assertFalse(stop_dashboard(self.paths, emit=lambda line: None))

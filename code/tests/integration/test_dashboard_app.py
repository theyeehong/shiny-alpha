import importlib.util
import json
from pathlib import Path
import socket
import tempfile
import unittest

from tests.fixtures.report_run import saved_report_run, SNAPSHOT


HAS_DASHBOARD = all(importlib.util.find_spec(name) for name in ("streamlit", "plotly", "psutil"))


@unittest.skipUnless(HAS_DASHBOARD, "Install .[dashboard] for dashboard app tests")
class DashboardAppTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny dashboard app ")
        self.addCleanup(self.temporary.cleanup)
        self.paths, self.folder = saved_report_run(Path(self.temporary.name) / "project")

    def app(self):
        from streamlit.testing.v1 import AppTest
        return AppTest.from_string("from shiny_alpha.dashboard.app import main\nmain(" + repr(str(self.paths.root)) + ")").run(timeout=60)

    def test_app_renders_hover_charts_and_metrics_from_the_saved_run(self):
        app = self.app()
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[0].value, "$4,800.00")
        self.assertEqual(len(app.get("plotly_chart")), 8)
        date_input = app.date_input[0]
        date_input.set_value((__import__("datetime").date(2020,1,2), __import__("datetime").date(2020,1,3))).run(timeout=60)
        self.assertFalse(app.exception)
        self.assertEqual(app.metric[1].value, "-4.00%")

    def test_failed_run_shows_error_diagnostics_without_charts(self):
        failed = self.folder.parent / "failed-run"
        failed.mkdir()
        (failed / "manifest.json").write_text(json.dumps({"status": "failed", "created_at": "2021-01-01", "error": "synthetic stop"}))
        app = self.app()
        app.checkbox[0].check().run(timeout=60)
        select = next(item for item in app.selectbox if item.label == "Experiment")
        select.select_index(0).run(timeout=60)
        self.assertFalse(app.exception)
        self.assertTrue(any("synthetic stop" in item.value for item in app.error))
        self.assertFalse(app.get("plotly_chart"))

    def test_managed_server_launch_reuse_and_stop(self):
        from shiny_alpha.dashboard.launcher import launch_dashboard, stop_dashboard
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        try:
            first = launch_dashboard(self.paths, SNAPSHOT, "completed-run", port=port, open_browser=False, emit=lambda line: None)
            state_path = self.paths.data / "cache/dashboard/server.json"
            first_state = json.loads(state_path.read_text())
            second = launch_dashboard(self.paths, SNAPSHOT, "completed-run", open_browser=False, emit=lambda line: None)
            self.assertEqual(first, second)
            self.assertEqual(first_state["pid"], json.loads(state_path.read_text())["pid"])
            self.assertTrue(stop_dashboard(self.paths, emit=lambda line: None))
            self.assertFalse(state_path.exists())
        finally:
            stop_dashboard(self.paths, emit=lambda line: None)

"""Publication, exact revision detection and independent audit gates."""

import contextlib
from dataclasses import replace
import importlib.util
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.backtest.run import run_backtest
from shiny_alpha.data.ingestion import checksum, write_json
from shiny_alpha.data.normalization import latest_normalization, normalize_snapshot
from shiny_alpha.data.pipeline import process_snapshot
from shiny_alpha.data.snapshots import snapshot_difference
from shiny_alpha.data.sql_export import export_catalog_sql
from shiny_alpha.data.storage.catalog import ResearchCatalog
from shiny_alpha.data.validation import audit_snapshot
from shiny_alpha.interfaces.cli import main
from shiny_alpha.research.preflight import inspect_market
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import create_snapshot, RUN_ID, payloads, replace_table


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research]")
class SystemWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="system workflow ")
        self.addCleanup(self.temporary.cleanup)
        self.paths, self.source = create_snapshot(Path(self.temporary.name) / "project with spaces", all_tables=True)

    def process(self, snapshot=RUN_ID, **options):
        return process_snapshot(self.paths, snapshot, memory_limit="512MB", threads=1,
                                emit=lambda _: None, **options)

    def test_pipeline_publishes_only_after_checks_and_resume_reuses_generation(self):
        report_path = self.process()
        report = json.loads(report_path.read_text())
        self.assertEqual(report["status"], "complete", report)
        pointer = json.loads((self.paths.data / "catalog/current.json").read_text())
        normalized_path, normalized = latest_normalization(self.paths, RUN_ID)
        digest = checksum(normalized_path)
        resumed = self.process(resume=report_path.parent.name)
        result = json.loads(resumed.read_text())
        self.assertEqual(result["status"], "complete", result)
        self.assertTrue(result["stages"]["audit"]["result"]["reused"])
        self.assertTrue(result["stages"]["normalization"]["result"]["reused"])
        self.assertEqual(pointer["normalization"], normalized["normalization_id"])
        self.assertEqual(digest, checksum(normalized_path))
        self.assertTrue((report_path.parent / "snapshot_difference.json").is_file())

    def test_changed_archive_cannot_replace_published_pointer(self):
        first = json.loads(self.process().read_text())
        self.assertEqual(first["status"], "complete", first)
        pointer = self.paths.data / "catalog/current.json"
        before = checksum(pointer)
        with (self.source / "stocks.csv.zip").open("ab") as stream:
            stream.write(b"changed")
        result = json.loads(self.process().read_text())
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failure"]["stage"], "source_integrity")
        self.assertEqual(result["failure"]["kind"], "data")
        self.assertEqual(before, checksum(pointer))

    def test_exact_snapshot_diff_detects_added_removed_and_revised_source_rows(self):
        first = self.process(publish=False)
        self.assertEqual(json.loads(first.read_text())["status"], "complete")
        new_id = "synthetic_next"
        new_folder = self.source.parent / new_id
        shutil.copytree(self.source, new_folder)
        manifest = json.loads((new_folder / "manifest.json").read_text())
        manifest["run_id"] = new_id
        write_json(new_folder / "manifest.json", manifest)
        header, rows = payloads(all_tables=True)["stocks"]
        rows = [list(row) for row in rows]
        rows[1][5] = "103"
        rows = rows[:2]  # Remove OLD.
        rows.append(["AAPL", "2020-01-06", "100", "103", "99", "102", "11000", "97", "408", "2020-06-01"])
        replace_table(new_folder, "stocks", header, rows)
        audit = audit_snapshot(self.paths, new_id, emit=lambda _: None)
        self.assertEqual(json.loads(audit.read_text())["status"], "passed")
        normalize_snapshot(self.paths, new_id, "512MB", 1, emit=lambda _: None)
        result = snapshot_difference(self.paths, RUN_ID, new_id, tables=["stocks"], memory_limit="512MB", threads=1)
        diff = result["detailed_tables"]["stocks"]
        self.assertEqual((diff["added_rows"], diff["removed_rows"], diff["changed_common_rows"]), (1, 1, 1))
        self.assertNotIn("_normalized_at", diff["compared_columns"])

    def test_exported_sql_registers_every_table_using_native_paths_with_spaces(self):
        result = json.loads(self.process(publish=False).read_text())
        self.assertEqual(result["status"], "complete")
        file = export_catalog_sql(self.paths, RUN_ID)
        import duckdb
        with duckdb.connect() as connection:
            connection.execute(file.read_text())
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM stocks").fetchone()[0], 3)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM tickers WHERE isdelisted").fetchone()[0], 1)
        self.assertEqual(file.read_text().count("CREATE OR REPLACE TEMP VIEW"), 14)

    def test_preflight_surfaces_internal_gaps_and_unchanged_zero_volume_runs(self):
        paths, normalized, catalog_file, checks, config = prepare_backtest(Path(self.temporary.name) / "market")
        with ResearchCatalog(paths, catalog_file, "512MB", 1) as catalog:
            catalog.connection.execute("CREATE TEMP TABLE changed AS SELECT * REPLACE("
                "CASE WHEN ticker='OLD' AND date BETWEEN DATE '2019-04-01' AND DATE '2019-04-15' THEN 0 ELSE volume END AS volume,"
                "CASE WHEN ticker='OLD' THEN 20 ELSE close END AS close,"
                "CASE WHEN ticker='OLD' THEN 20 ELSE closeadj END AS closeadj,"
                "CASE WHEN ticker='OLD' THEN 20 ELSE closeunadj END AS closeunadj) "
                "FROM stocks WHERE NOT(ticker='AAPL' AND date=DATE '2019-04-03')")
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW stocks AS SELECT * FROM changed")
            catalog.connection.execute("CREATE TEMP TABLE changed_actions AS SELECT * FROM actions UNION ALL "
                "SELECT * REPLACE('adrratiosplit' AS action,DATE '2019-04-05' AS date) FROM actions LIMIT 2")
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW actions AS SELECT * FROM changed_actions")
            result = inspect_market(CatalogMarket(catalog, config))
        self.assertGreater(result["internal_session_gaps"]["count"], 0)
        self.assertGreater(result["stale_price_candidates"]["count"], 0)
        self.assertTrue(result["warnings"])
        self.assertIn("adrratiosplit", [row["action"] for row in result["action_inventory"]])
        self.assertNotIn("adrratiosplit", [row["action"] for row in result["unsupported_action_types"]])

    def test_new_runs_record_audit_provenance_profile_names_and_cost_scenario(self):
        paths, normalized, catalog_file, checks, config = prepare_backtest(Path(self.temporary.name) / "backtest")
        result_path = run_backtest(paths, RUN_ID, replace(config, slippage_bps=100),
            generate_pdf=False, emit=lambda _: None, cost_scenario="no_trading_costs",
            run_metadata={"name": "Control", "tags": ["costs"], "notes": "Diagnostic"})
        result = json.loads(result_path.read_text())
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["accounting"]["status"], "passed")
        self.assertEqual(result["accounting"]["sessions_checked"], 86)
        self.assertEqual(result["configuration"]["slippage_bps"], 0)
        self.assertEqual(result["configuration"]["dividend_withholding"], config.dividend_withholding)
        self.assertEqual(result["metrics"]["trading"]["fees_usd"], 0)
        self.assertTrue(result["runtime"]["code_sha256"])
        profile = json.loads((result_path.parent / "profile.json").read_text())
        breakdown = profile["simulation_breakdown"]
        steps = {step["step"]: step for step in breakdown["steps"]}
        self.assertEqual(steps["corporate_action_lookup"]["calls"], result["accounting"]["sessions_checked"])
        self.assertGreater(steps["price_lookup"]["calls"], steps["corporate_action_lookup"]["calls"])
        self.assertGreater(steps["ledger_writes"]["calls"], steps["corporate_action_lookup"]["calls"])
        self.assertIn("portfolio_allocation", steps)
        self.assertGreaterEqual(breakdown["unattributed_seconds"], 0)
        self.assertAlmostEqual(sum(step["seconds"] for step in steps.values())
                               + breakdown["unattributed_seconds"], breakdown["seconds"])
        self.assertEqual(json.loads((result_path.parent / "annotations.json").read_text())["name"], "Control")
        # A failed replay must prevent publication of complete-period metrics.
        with patch("shiny_alpha.backtest.run.reconcile_ledgers") as replay:
            file = Path(self.temporary.name) / "bad_accounting.json"
            file.write_text(json.dumps({"status": "failed", "sessions_checked": 1, "errors": ["tampered cash"]}))
            replay.return_value = file
            # Place the report within the new output so its relative path is valid.
            def failed_audit(output, capital):
                target = output / "bad_accounting.json"
                shutil.copyfile(file, target)
                return target
            replay.side_effect = failed_audit
            failed_path = run_backtest(paths, RUN_ID, config, generate_pdf=False, emit=lambda _: None)
        failed = json.loads(failed_path.read_text())
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["failure"]["kind"], "accounting")
        self.assertFalse((failed_path.parent / "metrics.json").exists())

    def test_new_cli_commands_do_not_read_credentials_or_construct_provider_client(self):
        (self.paths.code / ".env").write_text("invalid env syntax")
        with contextlib.redirect_stdout(io.StringIO()), patch("shiny_alpha.interfaces.cli.load_env", side_effect=AssertionError("credential read")), patch("shiny_alpha.interfaces.cli.SharadarClient", side_effect=AssertionError("network client")):
            self.assertEqual(main(["--project-root", str(self.paths.root), "engine-check"]), 0)
            self.assertEqual(main(["--project-root", str(self.paths.root), "experiments", "list"]), 0)


if __name__ == "__main__":
    unittest.main()

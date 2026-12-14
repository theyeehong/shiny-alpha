"""Cross-table diagnostics with the ten-table core download scope."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.data.ingestion import write_json
from shiny_alpha.data.normalization import normalize_snapshot
from shiny_alpha.data.storage.catalog import build_catalog
from shiny_alpha.data.storage.engine import duckdb_module
from shiny_alpha.data.validation import audit_snapshot
from shiny_alpha.interfaces.cli import main
from shiny_alpha.research.readiness import research_check
from tests.fixtures.snapshot import RUN_ID, create_snapshot, payloads, replace_table


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research] for research checks")
class ResearchReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny alpha ")
        self.addCleanup(self.temporary.cleanup)
        self.paths, self.folder = create_snapshot(Path(self.temporary.name) / "project", all_tables=True)
        path = self.folder / "manifest.json"
        manifest = json.loads(path.read_text())
        for table in ("insiders", "holdings", "holdings_ticker", "holdings_investor"):
            manifest["requested_tables"].remove(table)
            manifest["tables"].pop(table)
        write_json(path, manifest)

    def build(self):
        report = audit_snapshot(self.paths, RUN_ID, emit=lambda line: None)
        self.assertEqual(json.loads(report.read_text())["status"], "passed")
        normalized = normalize_snapshot(self.paths, RUN_ID, "512MB", 1, emit=lambda line: None)
        catalog = build_catalog(self.paths, RUN_ID, emit=lambda line: None)
        return normalized, catalog

    def check(self, **kwargs):
        path = research_check(self.paths, RUN_ID, memory_limit="512MB", threads=1,
                              emit=lambda line: None, **kwargs)
        return json.loads(path.read_text())

    def test_core_ten_tables_pass_without_optional_investor_tables(self):
        self.build()
        report = self.check(verify_hashes=True)
        self.assertEqual(report["status"], "passed", report)
        self.assertTrue(report["integrity"]["sha256_verified"])
        self.assertEqual(report["price_coverage"]["securities"], 2)
        self.assertEqual(report["delisted_price_coverage"]["securities_with_prices"], 1)
        self.assertEqual(report["benchmark"]["rows"], 1)
        self.assertTrue(report["remaining_research_policies"])
        self.assertFalse(list((self.paths.data / "cache/catalog_queries").iterdir()))

    def test_priced_security_without_metadata_fails(self):
        header, rows = payloads()["stocks"]
        extra = list(rows[0])
        extra[0] = "UNMAPPED"
        replace_table(self.folder, "stocks", header, [*rows, extra])
        self.build()
        report = self.check()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["identity_checks"]["prices_without_equity_metadata"]["count"], 1)

    def test_verified_alias_is_resolved_and_delisted_identity_is_counted_once(self):
        header, rows = payloads()["tickers"]
        rows[1][2] = "OLD1"
        rows.append(["SF2", "00456", "OLD", "Y", "2019-01-01", "2020-01-02"])
        replace_table(self.folder, "tickers", header, rows)
        header, rows = payloads()["actions"]
        rows.append(["2020-01-02", "tickerchangefrom", "OLD1", "Synthetic", "", "OLD", "Synthetic"])
        replace_table(self.folder, "actions", header, rows)
        self.build()
        report = self.check(verify_hashes=True)
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["identity_checks"]["prices_without_equity_metadata"]["count"], 0)
        self.assertEqual(report["resolved_metadata_aliases"][0]["metadata_ticker"], "OLD1")
        self.assertEqual(report["delisted_price_coverage"]["metadata_securities"], 1)
        self.assertEqual(report["delisted_price_coverage"]["securities_with_prices"], 1)
        self.assertEqual(report["identity_checks"]["metadata_without_prices"], 0)

    def test_ambiguous_permanent_ids_are_not_silently_joined(self):
        header, rows = payloads()["tickers"]
        extra = list(rows[0])
        extra[1] = "99999"
        replace_table(self.folder, "tickers", header, [*rows, extra])
        self.build()
        report = self.check()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["identity_checks"]["ambiguous_security_ids"]["count"], 1)

    def test_price_edge_cases_are_reported_without_filtering_them_out(self):
        header, rows = payloads()["stocks"]
        rows[0][5] = "0"
        rows[0][6] = "-1"
        replace_table(self.folder, "stocks", header, rows)
        self.build()
        report = self.check()
        self.assertEqual(report["price_inputs"]["rows"], 3)
        self.assertEqual(report["price_inputs"]["unusable_close_rows"], 1)
        self.assertEqual(report["price_inputs"]["unusable_volume_rows"], 1)
        self.assertTrue(report["warnings"])

    def test_same_size_corruption_is_caught_when_hashes_are_requested(self):
        normalized, _ = self.build()
        manifest = json.loads(normalized.read_text())
        path = normalized.parent / manifest["tables"]["stocks"]["files"][0]["path"]
        content = bytearray(path.read_bytes())
        content[0] ^= 1
        path.write_bytes(content)
        report = self.check(verify_hashes=True)
        self.assertEqual(report["status"], "failed")
        self.assertTrue(any("SHA-256" in error for error in report["errors"]))

    def test_unregistered_parquet_cannot_silently_add_rows(self):
        normalized, _ = self.build()
        manifest = json.loads(normalized.read_text())
        original = normalized.parent / manifest["tables"]["stocks"]["files"][0]["path"]
        shutil.copyfile(original, original.with_name("unregistered.parquet"))
        report = self.check()
        self.assertEqual(report["status"], "failed")
        self.assertTrue(any("Unregistered" in error for error in report["errors"]))

    def test_catalog_generation_mismatch_fails(self):
        _, path = self.build()
        connection = duckdb_module().connect(str(path))
        connection.execute("UPDATE datasets SET normalization_id='wrong'")
        connection.close()
        report = self.check()
        self.assertEqual(report["status"], "failed")
        self.assertTrue(any("generation" in error for error in report["errors"]))

    def test_benchmark_ticker_is_a_parameter_not_executable_sql(self):
        self.build()
        report = self.check(benchmark="SPY' OR TRUE --")
        self.assertEqual(report["benchmark"]["rows"], 0)
        self.assertEqual(report["price_inputs"]["rows"], 3)

    def test_cli_runs_without_reading_env_or_constructing_provider(self):
        self.build()
        (self.paths.code / ".env").write_text("invalid env syntax")
        with contextlib.redirect_stdout(io.StringIO()), patch.dict(os.environ, {}, clear=True):
            with patch("shiny_alpha.interfaces.cli.SharadarClient", side_effect=AssertionError("No API")):
                result = main(["--project-root", str(self.paths.root), "research-check", RUN_ID,
                               "--verify-hashes", "--memory-limit", "512MB", "--threads", "1"])
        self.assertEqual(result, 0)


if __name__ == "__main__":
    unittest.main()

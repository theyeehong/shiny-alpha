"""Run these locally after installing .[research]; all inputs are synthetic."""

from datetime import date
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import checksum
from shiny_alpha.data.normalization import normalize_snapshot
from shiny_alpha.data.storage.catalog import ResearchCatalog, build_catalog
from shiny_alpha.data.validation import audit_snapshot
from tests.fixtures.snapshot import RUN_ID, create_snapshot, payloads, replace_table


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research] to test Parquet and DuckDB")
class ParquetCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny alpha ")
        self.addCleanup(self.temporary.cleanup)
        self.parent = Path(self.temporary.name)
        self.paths, self.folder = create_snapshot(self.parent / "project with spaces")

    def build(self):
        report = audit_snapshot(self.paths, RUN_ID, emit=lambda line: None)
        self.assertEqual(json.loads(report.read_text())["status"], "passed")
        normalized = normalize_snapshot(self.paths, RUN_ID, "512MB", 1, emit=lambda line: None)
        catalog = build_catalog(self.paths, RUN_ID, emit=lambda line: None)
        return normalized, catalog

    def test_round_trip_preserves_rows_units_dimensions_and_identifiers(self):
        raw_hash = checksum(self.folder / "stocks.csv.zip")
        normalized, catalog_path = self.build()
        manifest = json.loads(normalized.read_text())
        self.assertEqual(manifest["tables"]["stocks"]["rows"], 3)
        with ResearchCatalog(self.paths, catalog_path) as catalog:
            identifiers = catalog.connection.sql("SELECT permaticker FROM tickers ORDER BY permaticker").fetchall()
            self.assertEqual(identifiers, [("00123",), ("00456",)])
            dimensions = catalog.connection.sql("SELECT COUNT(DISTINCT dimension) FROM fundamentals").fetchall()[0][0]
            self.assertEqual(dimensions, 6)
            self.assertEqual(catalog.connection.sql("SELECT COUNT(*) FROM stocks WHERE ticker='OLD'").fetchall()[0][0], 1)
            prices = catalog.prices(["AAPL"], date(2020, 1, 1), date(2020, 1, 31))
            self.assertEqual(len(prices.fetchall()), 2)
            self.assertEqual(catalog.connection.sql("SELECT close, closeadj, closeunadj FROM stocks WHERE ticker='AAPL' ORDER BY date LIMIT 1").fetchall()[0], (100.0, 95.0, 400.0))
        self.assertEqual(checksum(self.folder / "stocks.csv.zip"), raw_hash)

    def test_asof_excludes_same_day_and_most_recent_restatement_dimensions(self):
        _, path = self.build()
        with ResearchCatalog(self.paths, path) as catalog:
            before = catalog.fundamentals_asof(date(2020, 5, 15)).project("revenue").fetchall()[0][0]
            after = catalog.fundamentals_asof(date(2020, 5, 16)).project("revenue").fetchall()[0][0]
            self.assertEqual((before, after), (100.0, 200.0))
            with self.assertRaises(ValueError):
                catalog.fundamentals_asof(date(2020, 5, 16), dimension="MRQ")

    def test_catalog_reopens_after_project_is_moved(self):
        _, path = self.build()
        relative_catalog = path.relative_to(self.paths.root)
        relocated = self.parent / "relocated project"
        self.paths.root.rename(relocated)
        paths = ProjectPaths.discover(relocated)
        with ResearchCatalog(paths, relocated / relative_catalog) as catalog:
            self.assertEqual(catalog.connection.sql("SELECT COUNT(*) FROM stocks").fetchall()[0][0], 3)

    def test_failed_audit_prevents_normalization(self):
        header, rows = payloads()["stocks"]
        replace_table(self.folder, "stocks", header, [*rows, rows[0]])
        audit_snapshot(self.paths, RUN_ID, emit=lambda line: None)
        with self.assertRaisesRegex(ValueError, "latest audit must pass"):
            normalize_snapshot(self.paths, RUN_ID, emit=lambda line: None)

    def test_changed_source_after_pass_is_rejected(self):
        audit_snapshot(self.paths, RUN_ID, emit=lambda line: None)
        with (self.folder / "stocks.csv.zip").open("ab") as output:
            output.write(b"changed")
        with self.assertRaisesRegex(ValueError, "changed after audit"):
            normalize_snapshot(self.paths, RUN_ID, emit=lambda line: None)

    def test_new_normalization_preserves_previous_generation(self):
        first, _ = self.build()
        second = normalize_snapshot(self.paths, RUN_ID, "512MB", 1, emit=lambda line: None)
        self.assertNotEqual(first.parent, second.parent)
        self.assertTrue(first.is_file())
        self.assertTrue(second.is_file())

    def test_all_fourteen_bundle_tables_round_trip(self):
        paths, _ = create_snapshot(self.parent / "full bundle project", all_tables=True)
        report = audit_snapshot(paths, RUN_ID, require_all=True, emit=lambda line: None)
        self.assertEqual(json.loads(report.read_text())["status"], "passed")
        normalized = normalize_snapshot(paths, RUN_ID, "512MB", 1, emit=lambda line: None)
        self.assertEqual(len(json.loads(normalized.read_text())["tables"]), 14)
        catalog_path = build_catalog(paths, RUN_ID, emit=lambda line: None)
        with ResearchCatalog(paths, catalog_path) as catalog:
            self.assertEqual(catalog.connection.sql("SELECT COUNT(*) FROM datasets").fetchall()[0][0], 14)
            self.assertEqual(catalog.connection.sql("SELECT investorid FROM holdings_investor").fetchall()[0][0], "00012")


if __name__ == "__main__":
    unittest.main()

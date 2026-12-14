"""Real streaming audits against synthetic ZIPs; no network or optional packages."""

import contextlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.data.ingestion import checksum, write_json
from shiny_alpha.data.schemas import build_schema, parse_value
from shiny_alpha.data.validation import audit_snapshot, latest_audit
from shiny_alpha.interfaces.cli import main
from tests.fixtures.snapshot import RUN_ID, create_snapshot, payloads, replace_table


class ProcessingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny alpha ")
        self.addCleanup(self.temporary.cleanup)
        self.paths, self.folder = create_snapshot(Path(self.temporary.name) / "project with spaces")

    def audit(self, require_all=False):
        path = audit_snapshot(self.paths, RUN_ID, require_all, emit=lambda line: None)
        return json.loads(path.read_text())

    def test_audit_counts_rows_dimensions_delistings_and_preserves_raw(self):
        before = {path.name: checksum(path) for path in self.folder.glob("*")}
        report = self.audit()
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["tables"]["stocks"]["rows"], 3)
        self.assertEqual(report["tables"]["fundamentals"]["dimensions"], ["ARQ", "ART", "ARY", "MRQ", "MRT", "MRY"])
        self.assertEqual(report["tables"]["tickers"]["delisted_equity_securities"], 1)
        self.assertEqual(report["tables"]["tickers"]["types"]["permaticker"], "VARCHAR")
        self.assertEqual(before, {path.name: checksum(path) for path in self.folder.glob("*")})

    def test_nullable_counterparty_keys_are_valid(self):
        report = self.audit()
        self.assertEqual(report["tables"]["actions"]["status"], "passed")
        self.assertEqual(report["tables"]["actions"]["missing"]["contraticker"], 1)

    def test_duplicate_keys_fail_without_silent_deduplication(self):
        header, rows = payloads()["stocks"]
        replace_table(self.folder, "stocks", header, [*rows, rows[0]])
        report = self.audit()
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["tables"]["stocks"]["duplicate_rows"], 1)
        self.assertEqual(report["tables"]["stocks"]["rows"], 4)

    def test_invalid_dates_and_nonfinite_numbers_fail(self):
        header, rows = payloads()["stocks"]
        rows[0][1] = "2020-02-30"
        rows[1][5] = "NaN"
        replace_table(self.folder, "stocks", header, rows)
        report = self.audit()
        values = report["tables"]["stocks"]["invalid_values"]
        self.assertEqual(values["date"], 1)
        self.assertEqual(values["close"], 1)
        self.assertEqual(report["status"], "failed")

    def test_normalized_numeric_key_collisions_are_rejected(self):
        data = payloads()
        header, rows = data["descriptions"]
        for definition in rows:
            if definition[:2] == ["actions", "value"]:
                definition[2] = "Y"
        replace_table(self.folder, "descriptions", header, rows)
        header, rows = data["actions"]
        duplicate = list(rows[0])
        duplicate[4] = "0.20"
        replace_table(self.folder, "actions", header, [*rows, duplicate])
        report = self.audit()
        self.assertEqual(report["tables"]["actions"]["duplicate_rows"], 1)
        self.assertEqual(report["status"], "failed")

    def test_changed_archive_is_rejected(self):
        with (self.folder / "stocks.csv.zip").open("ab") as output:
            output.write(b"changed")
        report = self.audit()
        self.assertEqual(report["tables"]["stocks"]["status"], "failed")
        self.assertEqual(report["status"], "failed")

    def test_missing_required_values_fail_but_missing_measurements_are_reported(self):
        header, rows = payloads()["fundamentals"]
        rows[0][6] = ""
        replace_table(self.folder, "fundamentals", header, rows)
        report = self.audit()
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["tables"]["fundamentals"]["missing"]["revenue"], 1)
        rows[0][0] = ""
        replace_table(self.folder, "fundamentals", header, rows)
        self.assertEqual(self.audit()["status"], "failed")

    def test_require_all_detects_missing_bundle_tables(self):
        report = self.audit(require_all=True)
        self.assertEqual(report["status"], "failed")
        self.assertTrue(any("Missing Bundle tables" in error for error in report["errors"]))

    def test_incomplete_snapshot_is_rejected(self):
        path = self.folder / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["status"] = "in_progress"
        write_json(path, manifest)
        self.assertEqual(self.audit()["status"], "failed")

    def test_no_delisted_equities_is_a_failed_universe_check(self):
        header, rows = payloads()["tickers"]
        rows[1][3] = "N"
        replace_table(self.folder, "tickers", header, rows)
        report = self.audit()
        self.assertEqual(report["status"], "failed")
        self.assertTrue(any("No delisted equities" in error for error in report["errors"]))

    def test_unknown_fields_are_preserved_as_text(self):
        header, rows = payloads()["stocks"]
        replace_table(self.folder, "stocks", [*header, "custom_code"], [row + ["001"] for row in rows])
        report = self.audit()
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["tables"]["stocks"]["types"]["custom_code"], "VARCHAR")
        self.assertTrue(report["tables"]["stocks"]["warnings"])

    def test_local_cli_does_not_read_credentials_or_create_api_client(self):
        (self.paths.code / ".env").write_text("This deliberately is not a valid env file")
        with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(io.StringIO()):
            with patch("shiny_alpha.interfaces.cli.SharadarClient", side_effect=AssertionError("No API access")):
                result = main(["--project-root", str(self.paths.root), "audit", RUN_ID])
        self.assertEqual(result, 0)

    def test_latest_failed_audit_blocks_fallback_to_an_older_pass(self):
        self.audit()
        with (self.folder / "stocks.csv.zip").open("ab") as output:
            output.write(b"changed")
        self.audit()
        _, report = latest_audit(self.paths, RUN_ID)
        self.assertEqual(report["status"], "failed")

    def test_legacy_filing_date_and_identifiers_keep_their_meaning(self):
        schema = build_schema("fundamentals", ["ticker", "dimension", "datekey", "reportperiod"], {})
        self.assertIn("datekey", schema.primary_keys)
        self.assertEqual(parse_value("00123", "VARCHAR"), "00123")
        with self.assertRaises(ValueError):
            parse_value("20200101", "DATE")

    def test_windows_display_uri_handles_spaces_without_changing_linux_paths(self):
        from unittest.mock import Mock
        # Exercise the public method on either host OS, with only native path resolution mocked.
        for native, expected in (("/mnt/c/a folder/file.json", "file:///C:/a%20folder/file.json"),
                                 ("/home/user/a folder", "file:///home/user/a%20folder")):
            with self.subTest(native=native):
                path = Mock(spec=Path)
                path.expanduser.return_value.resolve.return_value = PurePosixPath(native)
                self.assertEqual(self.paths.get_display_uri(path), expected)


if __name__ == "__main__":
    unittest.main()

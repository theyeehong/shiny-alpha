"""Exercise acquisition failures that could silently damage historical research."""

from dataclasses import replace
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request
from zipfile import ZIP_DEFLATED, ZipFile

from shiny_alpha.core.config import DownloadSettings, load_env
from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import download_snapshot, inspect_zip
from shiny_alpha.data.providers.sharadar import ProviderError, SecureRedirects, SharadarClient


def archive_bytes(table="stocks"):
    content = {
        "stocks": "ticker,date,close,closeadj,closeunadj\nAAPL,2025-01-02,100,99,100\n",
        "tickers": "ticker,permaticker,isdelisted\nOLD,123,Y\nAAPL,456,N\n",
    }[table]
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(f"{table}.csv", content)
    return output.getvalue()


class Response(io.BytesIO):
    def __init__(self, content, length=None):
        super().__init__(content)
        self.headers = {"Content-Length": str(len(content) if length is None else length)}


class QueueOpener:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request)
        response = next(self.responses)
        if isinstance(response, BaseException):
            raise response
        return response


class FixtureClient:
    def __init__(self, fail_table=None):
        self.fail_table = fail_table
        self.calls = []

    def download_bulk(self, table, target, progress):
        self.calls.append(table)
        if table == self.fail_table:
            target.write_bytes(b"partial")
            raise ProviderError("Simulated interruption")
        payload = archive_bytes(table)
        target.write_bytes(payload)
        return {"bytes": len(payload), "http_last_modified": None}


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "code").mkdir()
        (self.root / "data").mkdir()
        self.paths = ProjectPaths.discover(self.root)
        self.settings = DownloadSettings(tables=("tickers", "stocks"), retry_delay_seconds=0)

    def test_interruption_preserves_completed_table_and_resume_skips_it(self):
        failing = FixtureClient(fail_table="stocks")
        with self.assertRaises(ProviderError):
            download_snapshot(self.paths, self.settings, failing, emit=lambda line: None)
        snapshots = self.paths.raw / "sharadar/snapshots"
        folder = next(snapshots.iterdir())
        state = json.loads((folder / "manifest.json").read_text())
        self.assertEqual(state["status"], "interrupted")
        self.assertEqual(state["tables"]["tickers"]["status"], "complete")
        self.assertFalse((folder / "stocks.csv.zip").exists())
        self.assertFalse((folder / ".download.lock").exists())
        recovered = FixtureClient()
        manifest = download_snapshot(self.paths, self.settings, recovered, folder.name, emit=lambda line: None)
        self.assertEqual(recovered.calls, ["stocks"])
        self.assertEqual(json.loads(manifest.read_text())["status"], "complete")

    def test_resume_rejects_changed_archive(self):
        manifest = download_snapshot(self.paths, self.settings, FixtureClient(), emit=lambda line: None)
        (manifest.parent / "tickers.csv.zip").write_bytes(b"changed")
        with self.assertRaisesRegex(ProviderError, "missing or changed"):
            download_snapshot(self.paths, self.settings, FixtureClient(), manifest.parent.name, emit=lambda line: None)

    def test_resume_cannot_change_requested_tables(self):
        manifest = download_snapshot(self.paths, self.settings, FixtureClient(), emit=lambda line: None)
        with self.assertRaisesRegex(ProviderError, "configuration differs"):
            download_snapshot(self.paths, replace(self.settings, tables=("stocks",)),
                              FixtureClient(), manifest.parent.name, emit=lambda line: None)

    def test_failed_integrity_does_not_publish_completed_archive(self):
        client = FixtureClient()
        def corrupt(table, target, progress):
            target.write_bytes(b"<html>upstream error</html>")
            return {"bytes": target.stat().st_size}
        client.download_bulk = corrupt
        with self.assertRaises(ProviderError):
            download_snapshot(self.paths, self.settings, client, emit=lambda line: None)
        folder = next((self.paths.raw / "sharadar/snapshots").iterdir())
        self.assertFalse((folder / "tickers.csv.zip").exists())
        self.assertEqual(json.loads((folder / "manifest.json").read_text())["status"], "interrupted")

    def test_csv_missing_adjustment_columns_is_rejected(self):
        path = self.root / "bad.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr("stocks.csv", "ticker,date,close\nAAPL,2025-01-02,100\n")
        with self.assertRaisesRegex(ProviderError, "missing required columns"):
            inspect_zip(path, "stocks")

    def test_truncated_transfer_restarts_and_does_not_append_duplicate_bytes(self):
        payload = archive_bytes()
        opener = QueueOpener(Response(payload[:10], length=len(payload)), Response(payload))
        client = SharadarClient("private-test-credential", self.settings, opener)
        path = self.root / "stocks.part"
        client.download_bulk("stocks", path)
        self.assertEqual(path.read_bytes(), payload)
        self.assertEqual(len(opener.requests), 2)
        self.assertNotIn("private-test-credential", opener.requests[0].full_url)

    def test_auth_failure_is_not_retried_and_message_does_not_expose_key(self):
        secret = "private-test-credential"
        opener = QueueOpener(HTTPError(f"https://example.com/?api_key={secret}", 403,
                                      secret, {}, None))
        client = SharadarClient(secret, self.settings, opener)
        with self.assertRaises(ProviderError) as caught:
            client.status("stocks")
        self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(len(opener.requests), 1)

    def test_retryable_server_failure_is_retried(self):
        opener = QueueOpener(HTTPError("https://example.com", 503, "Unavailable", {}, None),
                             Response(b'{"table":"stocks","size":42,"link":"secret-url"}'))
        status = SharadarClient("private-test-credential", self.settings, opener).status("stocks")
        self.assertEqual(status, {"table": "stocks", "size": 42})
        self.assertEqual(len(opener.requests), 2)

    def test_redirect_drops_credentials_and_rejects_plain_http(self):
        request = Request("https://api.sharadar.com/v1.0/data/stocks?years=full")
        request.add_unredirected_header("x-api-key", "private-test-credential")
        handler = SecureRedirects()
        redirect = handler.redirect_request(request, None, 302, "Found", {}, "https://storage.example/file.zip")
        self.assertFalse(any(name.lower() == "x-api-key" for name, _ in redirect.header_items()))
        with self.assertRaises(ProviderError):
            handler.redirect_request(request, None, 302, "Found", {}, "http://storage.example/file.zip")

    def test_public_sample_key_cannot_download_full_history(self):
        client = SharadarClient("test-api-key", self.settings, QueueOpener())
        with self.assertRaisesRegex(ProviderError, "sample key"):
            client.download_bulk("stocks", self.root / "sample.part")

    def test_project_paths_are_independent_of_current_directory(self):
        previous = Path.cwd()
        try:
            os.chdir(self.root.parent)
            paths = ProjectPaths.discover(self.root)
            self.assertEqual(paths.raw, self.root / "data/raw")
            self.assertEqual(paths.get_uri(paths.raw), (self.root / "data/raw").resolve().as_uri())
        finally:
            os.chdir(previous)

    def test_env_values_are_not_executed_and_existing_key_is_preserved(self):
        env_file = self.root / ".env"
        env_file.write_text("SHARADAR_API_KEY=file-value\nLITERAL_VALUE='$(not-executed)'\n")
        with patch.dict(os.environ, {"SHARADAR_API_KEY": "existing-value"}):
            load_env(env_file)
            self.assertEqual(os.environ["SHARADAR_API_KEY"], "existing-value")
            self.assertEqual(os.environ["LITERAL_VALUE"], "$(not-executed)")

    def test_shorter_history_and_traversal_run_ids_are_rejected(self):
        with self.assertRaises(ValueError):
            replace(self.settings, history="5")
        with self.assertRaisesRegex(ProviderError, "Invalid run"):
            download_snapshot(self.paths, self.settings, FixtureClient(), "../escape", emit=lambda line: None)


if __name__ == "__main__":
    unittest.main()

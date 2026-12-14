"""Local database access: filtering, field definitions and immutable storage."""

from contextlib import redirect_stdout, redirect_stderr
from datetime import date
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.data.ingestion import checksum
from shiny_alpha.data.normalization import normalize_snapshot
from shiny_alpha.data.storage.catalog import build_catalog
from shiny_alpha.data.validation import audit_snapshot
from tests.fixtures.snapshot import RUN_ID, create_snapshot, replace_table, payloads


spec = importlib.util.spec_from_file_location("read_db", Path(__file__).resolve().parents[2] / "read_db.py")
reader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reader)


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research]")
class ReadDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="read db with spaces ")
        cls.paths, folder = create_snapshot(Path(cls.temporary.name) / "project", all_tables=True)
        header, rows = payloads(all_tables=True)["descriptions"]
        aliases = {"stocks": "SEP", "fundamentals": "SF1", "funds": "SFP"}
        replace_table(folder, "descriptions", header,
                      [[aliases.get(row[0], row[0]),
                        "datekey" if row[0] == "fundamentals" and row[1] == "date" else row[1],
                        *row[2:]] for row in rows])
        audit_snapshot(cls.paths, RUN_ID, emit=lambda line: None)
        cls.normalized = normalize_snapshot(cls.paths, RUN_ID, "512MB", 1, emit=lambda line: None)
        cls.catalog = build_catalog(cls.paths, RUN_ID, emit=lambda line: None)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def open(self):
        return reader.open_db(RUN_ID, project_root=self.paths.root, memory_limit="512MB", threads=1)

    def test_all_ten_readers_and_source_dictionary_aliases(self):
        with self.open() as db:
            for table in reader.TABLES:
                with self.subTest(table=table):
                    relation = getattr(reader, "read_" + table)(db, limit=1)
                    self.assertEqual(len(relation.fetchall()), 1)
                    schema = reader.describe_table(db, table)
                    self.assertEqual([field["column"] for field in schema], relation.columns)
            schema = {item["column"]: item for item in reader.describe_table(db, "stocks")}
            self.assertEqual(schema["date"]["type"], "DATE")
            self.assertEqual(schema["close"]["unit"], "numeric")
            self.assertTrue(schema["ticker"]["primary_key"])
            self.assertIn("_source_snapshot", schema)
            self.assertTrue(schema["_source_snapshot"]["description"])
            fundamental_schema = {item["column"]: item for item in reader.describe_table(db, "fundamentals")}
            self.assertTrue(fundamental_schema["date"]["primary_key"])

    def test_projection_dates_dimensions_and_parameterized_ticker(self):
        with self.open() as db:
            rows = reader.read_stocks(db, ticker="AAPL", start="2020-01-02",
                end="2020-01-03", columns=["ticker", "date", "close"], limit=1).fetchall()
            self.assertEqual(rows, [("AAPL", date(2020, 1, 3), 102.0)])
            self.assertEqual(reader.read_stocks(db, ticker="' OR 1=1 --").fetchall(), [])
            statements = reader.read_fundamentals(db, ticker="AAPL", dimension="ARQ", limit=20)
            self.assertEqual(len(statements.fetchall()), 2)
            self.assertEqual(reader.read_tickers(db, ticker="OLD").fetchall()[0][3], True)
            with self.assertRaises(ValueError):
                reader.read_stocks(db, columns=["close; DROP TABLE datasets"])
            with self.assertRaises(ValueError):
                reader.read_stocks(db, start="2021-01-01", end="2020-01-01")
            with self.assertRaises(ValueError):
                reader.read_descriptions(db, ticker="AAPL")
            with self.assertRaises(ValueError):
                reader.read_tickers(db, start="2020-01-01")
            with self.assertRaises(ValueError):
                reader.read_stocks(db, limit=0)

    def test_read_only_storage_and_cleaned_query_temporary_directory(self):
        before = (checksum(self.catalog), checksum(self.normalized))
        with self.open() as db:
            import duckdb
            with self.assertRaises(duckdb.Error):
                db.connection.execute("DELETE FROM datasets")
            reader.read_stocks(db, limit=2).fetchall()
        self.assertEqual(before, (checksum(self.catalog), checksum(self.normalized)))
        self.assertEqual(list((self.paths.data / "cache/catalog_queries").glob("query-*")), [])

    def test_cli_json_schema_and_bounded_preview(self):
        arguments = [RUN_ID, "--project-root", str(self.paths.root), "--memory-limit", "512MB", "--threads", "1"]
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            status = reader.main([*arguments, "--table", "stocks", "--ticker", "AAPL",
                                  "--columns", "ticker,date", "--limit", "1"])
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue()), [{"ticker": "AAPL", "date": "2020-01-03"}])
        self.assertIn("file:///", errors.getvalue())
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            self.assertEqual(reader.main([*arguments, "--table", "stocks", "--schema"]), 0)
        self.assertTrue(json.loads(output.getvalue())["stocks"])

    def test_editable_sql_block_and_queries_with_joins(self):
        sql = """
            WITH selected AS (SELECT * FROM stocks WHERE ticker = 'AAPL')
            SELECT p.ticker, COUNT(*) AS observations, MAX(p.close) AS highest
            FROM selected p JOIN tickers t ON p.ticker = t.ticker
            WHERE t."table" = 'stocks' GROUP BY p.ticker;
        """
        with self.open() as db:
            self.assertEqual(reader.query_sql(db, sql).fetchall(), [("AAPL", 2, 102.0)])
            self.assertTrue(reader.query_sql(db, "DESCRIBE stocks;").fetchall())
            with self.assertRaises(ValueError):
                reader.query_sql(db, "  ")
        output = io.StringIO()
        with patch.object(reader, "SQL", sql), redirect_stdout(output), redirect_stderr(io.StringIO()):
            status = reader.main([RUN_ID, "--project-root", str(self.paths.root),
                                  "--memory-limit", "512MB", "--threads", "1"])
        self.assertEqual(status, 0)
        self.assertIn("AAPL", output.getvalue())
        self.assertIn("observations", output.getvalue())


if __name__ == "__main__":
    unittest.main()

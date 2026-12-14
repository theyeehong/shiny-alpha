"""Offline FRED/ALFRED checks, including a revision and a missing CPI month."""

from datetime import date, timedelta
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.fred_pipeline import fred_pipeline, macro_observations, yield_curve_observation
from shiny_alpha.data.providers.fred import FredClient, FredError


def row(month, start, end, value):
    return {"date": month, "realtime_start": start, "realtime_end": end, "value": str(value)}


class LocalFred:
    def __init__(self, omit_cpi_history=False):
        self.omit_cpi_history = omit_cpi_history

    def pages(self, series, observation_start, as_of):
        assert observation_start == date(1980, 1, 1)
        values = []
        for year in range(1988, as_of.year + 1):
            for month in range(1, 13):
                observed = date(year, month, 1)
                following = (observed.replace(day=28) + timedelta(days=4)).replace(day=1)
                start = following.replace(day=14 if series == "CPIAUCNS" else 5)
                if start > as_of:
                    continue
                iso = observed.isoformat()
                value = {"FEDFUNDS": 5, "GS10": 5, "GS3M": 3}.get(series, 100 + (year - 1988) * 4 + month)
                if series == "CPIAUCNS" and iso == "1997-05-01" and self.omit_cpi_history:
                    continue
                if series == "CPIAUCNS" and iso == "2000-01-01":
                    values.append(row(iso, start.isoformat(), "2000-09-27", value))
                    start = date(2000, 9, 28)
                    value += 1
                if series == "CPIAUCNS" and iso == "2000-02-01":
                    value = "."
                if start <= as_of:
                    values.append(row(iso, start.isoformat(), as_of.isoformat(), value))
        yield {"observations": values}


class FredClientTests(unittest.TestCase):
    def test_fetches_intervals_and_all_pages(self):
        client = FredClient("a" * 32, page_size=1)
        pages = [{"count": 2, "offset": i, "observations": [i]} for i in range(2)]
        with patch.object(client, "_get", side_effect=pages) as get:
            result = list(client.pages("FEDFUNDS", date(1980, 1, 1), date(2000, 2, 1)))
        self.assertEqual(result, pages)
        self.assertEqual([call.args[0]["offset"] for call in get.call_args_list], [0, 1])
        self.assertEqual(get.call_args.args[0]["realtime_start"], "1776-07-04")
        self.assertEqual(get.call_args.args[0]["output_type"], 1)


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research]")
class FredPipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="fred pipeline ")
        self.addCleanup(temp.cleanup)
        self.paths = ProjectPaths(Path(temp.name))
        self.as_of = date(2001, 4, 15)
        self.pointer = self.paths.data / "catalog/fred_current.json"

    def run_pipeline(self, snapshot, **kwargs):
        with patch("shiny_alpha.data.fred_pipeline.new_run_id", return_value=snapshot):
            return fred_pipeline(self.paths, as_of=self.as_of, emit=lambda _: None, **kwargs)

    def test_normalizes_and_respects_release_dates_and_revisions(self):
        import duckdb

        snapshot = "20261110T000000Z_00000001"
        normalized = self.run_pipeline(snapshot, client=LocalFred())
        parquet = normalized.parent / "observations.parquet"
        with duckdb.connect(config={"threads": "1"}) as connection:
            def query(day):
                return {row[0]: row[1:] for row in
                        macro_observations(connection, parquet, as_of=date.fromisoformat(day))}
            jan = date(2000, 1, 1)
            self.assertNotIn(jan, query("2000-01-30"))
            self.assertEqual(query("2000-02-10")[jan], (5.0, None, None))
            self.assertEqual(query("2000-02-14")[jan][:2], (5.0, 149.0))
            self.assertAlmostEqual(query("2000-02-14")[jan][2], 100 * (149/145 - 1))
            self.assertEqual(query("2000-09-28")[jan][1], 150.0)
            self.assertIsNone(query("2001-04-15")[date(2001, 2, 1)][2])
            self.assertEqual(yield_curve_observation(connection, parquet, as_of=date(2000, 2, 4),
                                                     before_month=date(2000, 2, 1)),
                             (date(1999, 12, 1), 5, 3))
            self.assertEqual(yield_curve_observation(connection, parquet, as_of=date(2000, 2, 5),
                                                     before_month=date(2000, 2, 1)),
                             (date(2000, 1, 1), 5, 3))
        self.assertEqual(json.loads(self.pointer.read_text())["snapshot"], snapshot)

    def test_failed_replacement_preserves_existing_snapshot_then_valid_refresh_prunes_it(self):
        old = "20261110T000000Z_00000001"
        failed = "20261111T000000Z_00000002"
        new = "20261112T000000Z_00000003"
        first = self.run_pipeline(old, client=LocalFred())
        with self.assertRaisesRegex(FredError, "first 120-month window"):
            self.run_pipeline(failed, client=LocalFred(omit_cpi_history=True))
        self.assertEqual(json.loads(self.pointer.read_text())["snapshot"], old)
        self.assertTrue(first.exists())
        self.run_pipeline(new, client=LocalFred())
        self.assertFalse(first.parent.exists())
        self.assertFalse((self.paths.raw / "fred/snapshots" / old).exists())
        self.assertTrue((self.paths.raw / "fred/snapshots" / failed).exists())

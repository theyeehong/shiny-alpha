"""Download, validate and publish point-in-time monthly FRED/ALFRED data."""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import csv
import json
from math import isfinite
import os
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from shiny_alpha.core.config import read_env
from shiny_alpha.core.locking import exclusive_lock
from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.data.providers.fred import FredClient, FredError
from shiny_alpha.data.storage.engine import duckdb_module, literal
from shiny_alpha.data.retention import prune_snapshots


YIELD_CURVE_SERIES = ("GS10", "GS3M")
CREDIT_SPREAD_SERIES = ("BAA", "GS10")
SERIES = ("FEDFUNDS", "CPIAUCNS", *YIELD_CURVE_SERIES)
OBSERVATION_START = date(1980, 1, 1)
FIRST_DECISION = date(2000, 1, 31)
COLUMNS = ("series_id", "observation_month", "vintage_start", "vintage_end", "value")


def _source_date():
    # FRED uses a US release calendar. A previous UTC day is conservative if
    # Windows lacks IANA zones; vintage use at rebalance also excludes same day.
    try:
        return datetime.now(ZoneInfo("America/Chicago")).date()
    except ZoneInfoNotFoundError:
        return datetime.now(timezone.utc).date() - timedelta(days=1)


def _offset_month(month, offset):
    year, zero_month = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, zero_month + 1, 1)


def parse_vintages(series, pages, observation_start, as_of):
    intervals = defaultdict(list)
    for payload in pages:
        for row in payload["observations"]:
            try:
                month, start, end = (date.fromisoformat(row[name]) for name in
                                     ("date", "realtime_start", "realtime_end"))
                value = None if row["value"] == "." else float(row["value"])
                if (month.day != 1 or not observation_start <= month <= as_of
                        or not month <= start <= end or start > as_of
                        or value is not None and
                        (not isfinite(value) or series == "CPIAUCNS" and value <= 0)):
                    raise ValueError
            except (TypeError, ValueError, KeyError, OverflowError):
                raise FredError(f"Invalid observation or vintage interval in {series}.") from None
            # API may represent a still-valid vintage as open ended. No
            # snapshot should claim knowledge beyond its requested cutoff.
            intervals[month].append((start, min(end, as_of), value))
    if not intervals:
        raise FredError(f"No vintage intervals returned for {series}.")
    for month, values in sorted(intervals.items()):
        previous_end = date.min
        for start, end, value in sorted(values, key=lambda row: row[:2]):
            if start <= previous_end:
                raise FredError(f"Overlapping vintage intervals for {series} at {month}.")
            previous_end = end
            yield series, month, start, end, value


def macro_observations(connection, parquet, *, as_of):
    """Return ([month, rate, CPI index, CPI YoY] rows) as of a vintage date.

    For historical decisions pass the day before the rebalance where only
    release dates are known. An exact calendar-year join avoids treating a
    missing month as a 12-month lag or using a future revision.
    """
    return connection.execute("""
        WITH monthly AS (
            SELECT observation_month,
              max(value) FILTER (WHERE series_id = 'FEDFUNDS') AS fedfunds,
              max(value) FILTER (WHERE series_id = 'CPIAUCNS') AS cpi_index
            FROM read_parquet(?)
            WHERE series_id IN ('FEDFUNDS', 'CPIAUCNS') AND vintage_start <= ? AND vintage_end >= ?
            GROUP BY observation_month
        )
        SELECT m.observation_month, m.fedfunds, m.cpi_index,
               100 * (m.cpi_index / prior.cpi_index - 1) AS cpi_yoy
        FROM monthly m LEFT JOIN monthly prior
          ON prior.observation_month = m.observation_month - INTERVAL '12 months'
        ORDER BY m.observation_month
        """, [str(parquet), as_of, as_of]).fetchall()


def yield_curve_observation(connection, parquet, *, as_of, before_month):
    """Read the latest completed month with both yields known by the cutoff."""
    return connection.execute("""
        SELECT observation_month,
               max(value) FILTER (WHERE series_id = ?) AS long_yield,
               max(value) FILTER (WHERE series_id = ?) AS short_yield
        FROM read_parquet(?)
        WHERE series_id IN (?, ?) AND observation_month < ?
          AND vintage_start <= ? AND vintage_end >= ?
        GROUP BY observation_month
        HAVING long_yield IS NOT NULL AND short_yield IS NOT NULL
        ORDER BY observation_month DESC LIMIT 1
        """, [*YIELD_CURVE_SERIES, str(parquet), *YIELD_CURVE_SERIES, before_month, as_of, as_of]).fetchone()


def credit_spread_observations(connection, parquet, *, as_of, before_month, window_months):
    """Pair monthly Baa and Treasury yields from the same ALFRED cutoff."""
    return connection.execute("""
        SELECT observation_month,
               round(max(value) FILTER (WHERE series_id = ?) -
                     max(value) FILTER (WHERE series_id = ?), 10) AS spread
        FROM read_parquet(?)
        WHERE series_id IN (?, ?) AND observation_month >= ? AND observation_month < ?
          AND vintage_start <= ? AND vintage_end >= ?
        GROUP BY observation_month
        HAVING spread IS NOT NULL
        ORDER BY observation_month
        """, [*CREDIT_SPREAD_SERIES, str(parquet), *CREDIT_SPREAD_SERIES,
              _offset_month(before_month, -window_months - 2), before_month, as_of, as_of]).fetchall()


def _curve_coverage(connection, parquet, cutoff):
    month = cutoff.replace(day=1)
    observation = yield_curve_observation(connection, parquet, as_of=cutoff, before_month=month)
    if observation is None or observation[0] < _offset_month(month, -2):
        raise FredError(f"No recent paired Treasury yields at vintage cutoff {cutoff}.")
    return {"latest_available_month": observation[0].isoformat()}


def _coverage(rows, cutoff, *, full_window):
    by_month = {row[0]: row for row in rows}
    result = {}
    series = [(1, "fedfunds"), (3, "cpi_yoy")]
    if not full_window:
        series.insert(1, (2, "cpi_index"))
    for index, name in series:
        valid = [row[0] for row in rows if row[index] is not None]
        # A missing source month (e.g. October 2025) also makes the YoY
        # unavailable the following year, even when the CPI index is fresh.
        if not valid or ((full_window or index != 3)
                         and valid[-1] < _offset_month(cutoff.replace(day=1), -2)):
            raise FredError(f"No recent {name} observation at vintage cutoff {cutoff}.")
        latest = valid[-1]
        prior = [_offset_month(latest, -lag) for lag in range(120, 0, -1)]
        if full_window and any(month not in by_month or by_month[month][index] is None
                               for month in prior):
            raise FredError(f"Missing {name} readings in the first 120-month window at {cutoff}.")
        result[name] = {"first_available_month": valid[0].isoformat(),
                        "latest_available_month": latest.isoformat(), "available_months": len(valid)}
    return result


def fred_pipeline(paths, *, keep_snapshots=False, include_credit_spread=False, client=None, as_of=None, emit=print):
    """Keep original API JSON, write typed Parquet, and publish only after validation."""
    duckdb = duckdb_module()
    as_of = as_of or _source_date()
    cutoff = FIRST_DECISION - timedelta(days=1)
    if as_of < cutoff:
        raise ValueError("FRED snapshot must cover the January 2000 starting rebalance.")
    if client is None:
        key = os.getenv("FRED_API_KEY") or read_env(paths.code / ".env", keys={"FRED_API_KEY"}).get("FRED_API_KEY", "")
        client = FredClient(key.strip())

    with exclusive_lock(paths.data / "cache/locks/fred-pipeline.lock"):
        snapshot = new_run_id()
        raw = paths.raw / "fred/snapshots" / snapshot
        final = paths.data / "normalized/fred" / snapshot
        building = final.with_name(f".{snapshot}.building")
        pointer = paths.data / "catalog/fred_current.json"
        pointer.parent.mkdir(parents=True, exist_ok=True)
        raw.mkdir(parents=True)
        building.mkdir(parents=True)
        manifest = {"provider": "fred", "schema_version": 1, "run_id": snapshot,
                    "status": "in_progress", "created_at": utc_now(), "as_of": as_of.isoformat(),
                    "observation_start": OBSERVATION_START.isoformat(), "series": {}}
        raw_manifest = raw / "manifest.json"
        write_json(raw_manifest, manifest)
        emit(f"FRED/ALFRED snapshot: {snapshot}")
        try:
            counts = {}
            temp = building / "observations.csv"
            with temp.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(COLUMNS)
                series_ids = dict.fromkeys((*SERIES, *CREDIT_SPREAD_SERIES)) if include_credit_spread else SERIES
                for series in series_ids:
                    pages = []

                    def save_pages():
                        for index, page in enumerate(client.pages(series, OBSERVATION_START, as_of)):
                            path = raw / f"{series}-{index:04d}.json"
                            write_json(path, page)
                            pages.append({"name": path.name, "sha256": checksum(path)})
                            yield page

                    rows = list(parse_vintages(series, save_pages(), OBSERVATION_START, as_of))
                    writer.writerows(rows)
                    counts[series] = len(rows)
                    manifest["series"][series] = {"pages": pages, "rows": len(rows)}
                    emit(f"{series}: validated {len(rows):,} vintage intervals")
            parquet = building / "observations.parquet"
            connection = duckdb.connect(config={"threads": "1"})
            try:
                connection.execute(f"""
                    COPY (SELECT * FROM read_csv({literal(temp.as_posix())}, header=true, auto_detect=false,
                        delim=',', columns={{'series_id':'VARCHAR','observation_month':'DATE',
                        'vintage_start':'DATE','vintage_end':'DATE','value':'DOUBLE'}}))
                    TO {literal(parquet.as_posix())} (FORMAT PARQUET, COMPRESSION ZSTD)
                    """)
                actual = dict(connection.execute("SELECT series_id, count(*) FROM read_parquet(?) GROUP BY 1",
                                                 [str(parquet)]).fetchall())
                if actual != counts:
                    raise FredError("Vintage counts changed during normalization.")
                first = _coverage(macro_observations(connection, parquet, as_of=cutoff), cutoff, full_window=True)
                latest = _coverage(macro_observations(connection, parquet, as_of=as_of), as_of, full_window=False)
                first["yield_curve"] = _curve_coverage(connection, parquet, cutoff)
                latest["yield_curve"] = _curve_coverage(connection, parquet, as_of)
            finally:
                connection.close()
                temp.unlink(missing_ok=True)
            manifest.update(status="complete", completed_at=utc_now())
            write_json(raw_manifest, manifest)
            normalized = {**manifest, "raw_manifest_sha256": checksum(raw_manifest),
                          "observations": parquet.name, "observations_sha256": checksum(parquet),
                          "first_decision": FIRST_DECISION.isoformat(),
                          "first_decision_vintage_cutoff": cutoff.isoformat(),
                          "first_decision_coverage": first, "latest_coverage": latest}
            write_json(building / "manifest.json", normalized)
            previous = json.loads(pointer.read_text()) if pointer.is_file() else {}
            if previous.get("as_of", "") > as_of.isoformat():
                raise FredError("FRED snapshot is older than the current publication.")
            building.replace(final)
            published_manifest = final / "manifest.json"
            write_json(pointer, {"snapshot": snapshot, "as_of": as_of.isoformat(),
                "normalized_manifest": published_manifest.relative_to(paths.root).as_posix(),
                "normalized_manifest_sha256": checksum(published_manifest)})
        except (Exception, KeyboardInterrupt):
            manifest.update(status="failed", stopped_at=utc_now())
            write_json(raw_manifest, manifest)
            raise

        if not keep_snapshots:
            cleanup = prune_snapshots(paths, "fred", snapshot, emit=emit)
            write_json(final / "retention.json", cleanup)
        emit(f"FRED/ALFRED ready: {paths.get_display_uri(final)}")
        return published_manifest

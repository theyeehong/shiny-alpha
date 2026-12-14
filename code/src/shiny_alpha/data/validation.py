"""Offline full-file audits using streaming CSV and disk-backed duplicate checks."""

from collections import Counter
from contextlib import contextmanager
import csv
import io
import json
from pathlib import Path
import re
import sqlite3
import tempfile
from zipfile import ZipFile

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.data.providers.sharadar import TABLES
from shiny_alpha.data.schemas import build_schema, canonical_header, canonical_table, parse_value


PROCESSING_VERSION = 1


def snapshot_folder(paths: ProjectPaths, run_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", run_id):
        raise ValueError("Invalid snapshot ID; use the run identifier, not a path.")
    return paths.raw / "sharadar/snapshots" / run_id


def read_manifest(paths: ProjectPaths, run_id: str) -> tuple[Path, dict]:
    folder = snapshot_folder(paths, run_id)
    file=folder/'manifest.json'
    try:
        manifest = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        workflow_file=paths.data/'experiments/data_pipelines'/run_id/'pipeline.json'
        workflow={}
        if workflow_file.is_file():
            try:
                workflow=json.loads(workflow_file.read_text(encoding='utf-8'))
            except (OSError,ValueError):
                pass
        if workflow.get('workflow_id')==run_id:
            source=workflow.get('snapshot')
            if isinstance(source,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,95}',source):
                raise ValueError(f"'{run_id}' is a data-pipeline workflow ID, not a raw snapshot ID. Use snapshot '{source}' with backtest/audit/normalize. Resume the workflow if needed: shiny-alpha data-pipeline --resume {run_id}") from None
            raise ValueError(f"'{run_id}' is a data-pipeline workflow ID; no raw snapshot is registered yet. Resume: shiny-alpha data-pipeline --resume {run_id}") from None
        available=sorted((path.parent.name for path in folder.parent.glob('*/manifest.json')
                          if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,95}',path.parent.name)),reverse=True)[:5]
        hint=(' Local snapshot IDs: '+', '.join(available)+'.') if available else ' No local snapshot manifests were found.'
        raise ValueError(f"Raw snapshot manifest not found for '{run_id}'.{hint}\nMissing: {paths.get_display_uri(file)}\nCheck the snapshot ID or finish its download; data-pipeline workflow IDs are separate.") from None
    if manifest.get("run_id") != run_id or manifest.get("provider") != "sharadar_direct":
        raise ValueError("Snapshot manifest identity/provider does not match.")
    return folder, manifest


@contextmanager
def csv_member(archive: ZipFile, member):
    with archive.open(member) as source:
        with io.TextIOWrapper(source, encoding="utf-8-sig", newline="") as text:
            yield csv.reader(text, strict=True)


def csv_members(archive: ZipFile):
    members = [item for item in archive.infolist()
               if not item.is_dir() and item.filename.lower().endswith(".csv")]
    if not members:
        raise ValueError("Archive has no CSV members.")
    return members


def load_dictionary(folder: Path) -> dict:
    path = folder / "descriptions.csv.zip"
    if not path.is_file():
        return {}
    dictionary = {}
    with ZipFile(path) as archive:
        for member in csv_members(archive):
            with csv_member(archive, member) as reader:
                header = canonical_header(next(reader, []))
                for row in reader:
                    if not row:
                        continue
                    if len(row) != len(header):
                        raise ValueError("Malformed descriptions row.")
                    record = dict(zip(header, row))
                    table = canonical_table(record.get("table", ""))
                    name = record.get("indicator", "").strip().lower()
                    if not table or not name:
                        raise ValueError("Descriptions has a missing table/indicator.")
                    dictionary.setdefault(table, {})[name] = {
                        "unit": record.get("unittype", ""),
                        "primary_key": record.get("isprimarykey", "").strip().lower() in {"y", "yes", "true", "1"},
                    }
    return dictionary


def audit_table(path: Path, table: str, dictionary: dict, cache: Path, emit=print) -> dict:
    result = {"status": "passed", "rows": 0, "blank_lines": 0, "malformed_rows": 0,
              "errors": [], "warnings": [], "invalid_samples": {}}
    missing, invalid, date_min, date_max, anomaly = Counter(), Counter(), {}, {}, Counter()
    tickers, delisted, delisted_equities, dimensions = set(), set(), set(), set()
    schema = None
    pending = []
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"audit-{table}-", dir=cache) as scratch:
        database = sqlite3.connect(str(Path(scratch) / "keys.sqlite"))
        try:
            database.execute("PRAGMA journal_mode=OFF")
            database.execute("PRAGMA synchronous=OFF")
            database.execute("PRAGMA temp_store=FILE")
            database.execute("PRAGMA cache_size=-16384")
            database.execute("CREATE TABLE keys (key TEXT NOT NULL)")
            with ZipFile(path) as archive:
                for member in csv_members(archive):
                    with csv_member(archive, member) as reader:
                        member_schema = build_schema(table, next(reader, []), dictionary)
                        if schema is None:
                            schema = member_schema
                        elif member_schema.columns != schema.columns:
                            raise ValueError("CSV members have inconsistent columns/order.")
                        for row in reader:
                            if not row:
                                result["blank_lines"] += 1
                                continue
                            result["rows"] += 1
                            if len(row) != len(schema.columns):
                                result["malformed_rows"] += 1
                                continue
                            raw, parsed = {}, {}
                            for name, value in zip(schema.columns, row):
                                value = value.strip()
                                raw[name] = value or None
                                if not value:
                                    missing[name] += 1
                                try:
                                    parsed[name] = parse_value(value, schema.types[name])
                                except (ValueError, OverflowError):
                                    invalid[name] += 1
                                    parsed[name] = None
                                    samples = result["invalid_samples"].setdefault(name, [])
                                    if len(samples) < 5:
                                        samples.append(value[:160])
                                if schema.types[name] == "DATE" and parsed[name] is not None:
                                    value_date = parsed[name].isoformat()
                                    date_min[name] = min(date_min.get(name, value_date), value_date)
                                    date_max[name] = max(date_max.get(name, value_date), value_date)
                            # Compare keys as they will be stored: numeric 1 and 1.0,
                            # or Boolean Y and true, must not become duplicate Parquet keys.
                            key = tuple(value.isoformat() if schema.types[name] == "DATE" and value is not None
                                        else value for name in schema.primary_keys for value in [parsed[name]])
                            pending.append((json.dumps(key, ensure_ascii=False, separators=(",", ":")),))
                            if len(pending) >= 50_000:
                                database.executemany("INSERT INTO keys VALUES (?)", pending)
                                database.commit()
                                pending.clear()
                            if raw.get("ticker"):
                                tickers.add(raw["ticker"])
                            if table == "tickers" and parsed.get("isdelisted") is True:
                                identity = raw.get("permaticker") or raw["ticker"]
                                delisted.add(identity)
                                if canonical_table(raw.get("table") or "") == "stocks":
                                    delisted_equities.add(identity)
                            if table == "fundamentals" and raw.get("dimension"):
                                dimensions.add(raw["dimension"])
                            if table in {"stocks", "funds"}:
                                for name in ("close", "closeadj", "closeunadj"):
                                    if parsed.get(name) is not None and parsed[name] <= 0:
                                        anomaly[f"nonpositive_{name}"] += 1
                                if parsed.get("volume") is not None and parsed["volume"] < 0:
                                    anomaly["negative_volume"] += 1
                                if parsed.get("high") is not None and parsed.get("low") is not None:
                                    if parsed["high"] < parsed["low"]:
                                        anomaly["high_below_low"] += 1
                            if result["rows"] % 1_000_000 == 0:
                                emit(f"{table}: audited {result['rows']:,} rows")
            database.executemany("INSERT INTO keys VALUES (?)", pending)
            database.commit()
            emit(f"{table}: checking duplicate primary keys on disk")
            duplicates = database.execute(
                "SELECT COUNT(*), COALESCE(SUM(n-1),0) FROM "
                "(SELECT COUNT(*) n FROM keys GROUP BY key HAVING COUNT(*) > 1)"
            ).fetchone()
            samples = database.execute(
                "SELECT key, COUNT(*) n FROM keys GROUP BY key HAVING COUNT(*)>1 LIMIT 5"
            ).fetchall() if duplicates[0] else []
        finally:
            database.close()
    if schema is None:
        raise ValueError("No CSV schema found.")
    result.update(columns=list(schema.columns), types=schema.types, units=schema.units,
                  primary_keys=list(schema.primary_keys), required_values=list(schema.required_values),
                  missing={name: missing[name] for name in schema.columns},
                  invalid_values={name: invalid[name] for name in schema.columns},
                  date_ranges={name: {"min": date_min[name], "max": date_max[name]} for name in date_min},
                  duplicate_groups=duplicates[0], duplicate_rows=duplicates[1],
                  duplicate_samples=[{"key": json.loads(key), "count": count} for key, count in samples],
                  distinct_tickers=len(tickers), anomalies=dict(anomaly))
    if not result["rows"]:
        result["errors"].append("CSV contains no data rows.")
    if result["malformed_rows"]:
        result["errors"].append("Some CSV rows have the wrong number of columns.")
    if sum(invalid.values()):
        result["errors"].append("Some values cannot be converted to their declared types.")
    if any(missing[name] for name in schema.required_values):
        result["errors"].append("Required identity/date fields contain missing values.")
    if duplicates[1]:
        result["errors"].append("Duplicate primary keys found; records were not silently deduplicated.")
    if schema.untyped_columns:
        result["warnings"].append("Fields without type metadata are preserved as text: " +
                                  ", ".join(schema.untyped_columns))
    if anomaly:
        result["warnings"].append("Price/volume anomalies need review; see anomaly counts.")
    if table == "tickers":
        result.update(delisted_securities=len(delisted), delisted_equity_securities=len(delisted_equities))
    if table == "fundamentals":
        result["dimensions"] = sorted(dimensions)
        expected = {"ARQ", "ARY", "ART", "MRQ", "MRY", "MRT"}
        if dimensions - expected:
            result["errors"].append("Unrecognized fundamental reporting dimensions.")
        if expected - dimensions:
            result["warnings"].append("Missing reporting dimensions: " + ", ".join(sorted(expected - dimensions)))
    result["status"] = "failed" if result["errors"] else "passed"
    return result


def audit_snapshot(paths: ProjectPaths, run_id: str, require_all: bool = False, emit=print) -> Path:
    folder, manifest = read_manifest(paths, run_id)
    output = paths.data / "experiments/data_audits" / run_id / new_run_id()
    output.mkdir(parents=True)
    report_path = output / "audit.json"
    manifest_hash = checksum(folder / "manifest.json")
    report = {"schema_version": PROCESSING_VERSION, "source_run_id": run_id,
              "source_manifest_sha256": manifest_hash, "created_at": utc_now(),
              "require_all_tables": require_all, "errors": [], "warnings": [], "tables": {}}
    requested = manifest.get("requested_tables", [])
    if (not isinstance(requested, list) or not requested or
            not all(isinstance(table, str) and table in TABLES for table in requested)
            or len(set(requested)) != len(requested)):
        report["errors"].append("Manifest has an invalid requested-table list.")
        requested = []
    if manifest.get("status") != "complete" or manifest.get("history") != "full":
        report["errors"].append("Snapshot must be complete and request full history.")
    if (folder / ".download.lock").exists():
        report["errors"].append("Snapshot still has an active/stale download lock.")
    if require_all and (missing := TABLES - set(requested)):
        report["errors"].append("Missing Bundle tables: " + ", ".join(sorted(missing)))
    dictionary = {}
    if not report["errors"]:
        try:
            dictionary = load_dictionary(folder)
        except Exception as error:
            report["errors"].append(f"Cannot read field definitions ({type(error).__name__}): {error}")
        if not dictionary:
            report["warnings"].append("No source field definitions available; unknown fields remain text.")
        previous_limit = csv.field_size_limit()
        csv.field_size_limit(16 * 1024 * 1024)
        try:
            for table in requested:
                emit(f"{table}: verifying archive size, SHA-256, CSV values and keys")
                entry = manifest.get("tables", {}).get(table, {})
                archive = folder / f"{table}.csv.zip"
                try:
                    if entry.get("status") != "complete" or entry.get("filename") != archive.name:
                        raise ValueError("Table is not marked complete with its expected filename.")
                    if not archive.is_file() or archive.stat().st_size != entry.get("bytes"):
                        raise ValueError("Archive is missing or its byte count changed.")
                    if checksum(archive) != entry.get("sha256"):
                        raise ValueError("Archive SHA-256 does not match the download manifest.")
                    table_report = audit_table(archive, table, dictionary, paths.data / "cache/audit", emit)
                    # Re-check after streaming to detect concurrent changes.
                    if checksum(archive) != entry["sha256"]:
                        raise ValueError("Archive changed while it was being audited.")
                    table_report["source_sha256"] = entry["sha256"]
                    report["tables"][table] = table_report
                except Exception as error:
                    report["tables"][table] = {"status": "failed", "errors": [str(error)],
                                                "failure_type": type(error).__name__}
                result = report["tables"][table]
                emit(f"{table}: {result['status']} ({result.get('rows', 0):,} rows)")
                for error in result.get("errors", []):
                    emit(f"  ERROR: {error}")
        finally:
            csv.field_size_limit(previous_limit)
    tickers = report["tables"].get("tickers", {})
    if "stocks" in requested and tickers.get("status") == "passed":
        if tickers.get("delisted_equity_securities", 0) == 0:
            report["errors"].append("No delisted equities found in the securities metadata.")
    if checksum(folder / "manifest.json") != manifest_hash:
        report["errors"].append("Download manifest changed during the audit.")
    failed = report["errors"] or any(item["status"] != "passed" for item in report["tables"].values())
    report.update(status="failed" if failed else "passed", completed_at=utc_now())
    write_json(report_path, report)
    write_audit_summary(output / "audit.md", report)
    for error in report["errors"]:
        emit(f"ERROR: {error}")
    emit(f"Audit {report['status']}: {paths.get_display_uri(report_path)}")
    emit(f"Readable report: {paths.get_display_uri(output / 'audit.md')}")
    return report_path


def write_audit_summary(path: Path, report: dict) -> None:
    lines = ["# Offline data audit", "", f"Snapshot: `{report['source_run_id']}`", "",
             f"Result: **{report['status'].upper()}**", "",
             "| Table | Status | Rows | Duplicate rows | Invalid values |",
             "| --- | --- | ---: | ---: | ---: |"]
    for table, info in report["tables"].items():
        invalid = sum(info.get("invalid_values", {}).values())
        lines.append(f"| {table} | {info['status']} | {info.get('rows', 0):,} | "
                     f"{info.get('duplicate_rows', 0):,} | {invalid:,} |")
    for title, notes in (("Errors", report["errors"]), ("Warnings", report["warnings"])):
        if notes:
            lines.extend(["", f"## {title}", "", *[f"- {note}" for note in notes]])
    for table, info in report["tables"].items():
        notes = info.get("errors", []) + info.get("warnings", [])
        ranges = info.get("date_ranges", {})
        if notes or ranges or table == "tickers":
            lines.extend(["", f"## {table}", ""])
            lines.extend(f"- {note}" for note in notes)
            lines.extend(f"- `{field}`: {bounds['min']} to {bounds['max']}" for field, bounds in ranges.items())
            if table == "tickers":
                lines.append(f"- Delisted equity securities: {info.get('delisted_equity_securities', 0):,}")
    lines.extend(["", "The JSON report includes per-column missing values, units, types, primary keys and examples.",
                  "Passing this audit does not certify complete historical coverage, tradability or point-in-time vendor availability.", ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def latest_audit(paths: ProjectPaths, run_id: str) -> tuple[Path, dict]:
    snapshot_folder(paths, run_id)  # Validate the ID before resolving report paths.
    candidates = []
    for path in (paths.data / "experiments/data_audits" / run_id).glob("*/audit.json"):
        report = json.loads(path.read_text(encoding="utf-8"))
        candidates.append((report.get("created_at", ""), path, report))
    if not candidates:
        raise ValueError("Run the offline audit command for this snapshot first.")
    _, path, report = max(candidates, key=lambda item: item[0])
    return path, report

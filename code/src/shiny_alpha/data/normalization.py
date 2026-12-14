"""Audited ZIP -> typed Parquet, one source table at a time."""

import json
from pathlib import Path
import shutil
import tempfile
from zipfile import ZipFile

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.data.schemas import build_schema, BOOL_FALSE, BOOL_TRUE
from shiny_alpha.data.storage.engine import duckdb_module, identifier, literal, processing_config
from shiny_alpha.data.validation import (
    PROCESSING_VERSION, csv_member, csv_members, latest_audit, load_dictionary, read_manifest,
)


def typed_expression(name: str, kind: str) -> str:
    source = f"NULLIF(TRIM({identifier(name)}), '')"
    if kind not in {"VARCHAR", "DATE", "BOOLEAN", "DOUBLE"}:
        raise ValueError("Unsupported normalized column type.")
    if kind == "BOOLEAN":
        yes = ",".join(literal(value) for value in sorted(BOOL_TRUE))
        no = ",".join(literal(value) for value in sorted(BOOL_FALSE))
        expression = (f"CASE WHEN {source} IS NULL THEN NULL "
                      f"WHEN LOWER({source}) IN ({yes}) THEN TRUE "
                      f"WHEN LOWER({source}) IN ({no}) THEN FALSE "
                      "ELSE error('Invalid Boolean value after audit') END")
    else:
        expression = source if kind == "VARCHAR" else f"CAST({source} AS {kind})"
    return f"{expression} AS {identifier(name)}"


def normalized_root(paths: ProjectPaths, run_id: str) -> Path:
    read_manifest(paths, run_id)  # Validates source identity and prevents path traversal.
    return paths.data / "normalized/sharadar" / run_id


def latest_normalization(paths: ProjectPaths, run_id: str) -> tuple[Path, dict]:
    candidates = []
    for path in normalized_root(paths, run_id).glob("*/manifest.json"):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if not path.parent.name.startswith(".") and manifest.get("status") == "complete":
            candidates.append((manifest.get("created_at", ""), path, manifest))
    if not candidates:
        raise ValueError(f"No completed normalized dataset for snapshot '{run_id}'. Run: shiny-alpha data-pipeline --snapshot {run_id}")
    _, path, manifest = max(candidates, key=lambda item: item[0])
    return path, manifest


def normalize_snapshot(paths: ProjectPaths, run_id: str, memory_limit="8GB", threads=4, emit=print) -> Path:
    duckdb = duckdb_module()
    folder, source = read_manifest(paths, run_id)
    audit_path, audit = latest_audit(paths, run_id)
    if audit.get("status") != "passed" or audit.get("schema_version") != PROCESSING_VERSION:
        raise ValueError("The latest audit must pass with the current processing version.")
    if source.get("status") != "complete" or (folder / ".download.lock").exists():
        raise ValueError("Source snapshot is not complete or is still locked.")
    if audit.get("source_manifest_sha256") != checksum(folder / "manifest.json"):
        raise ValueError("Source manifest changed after the audit; audit again.")
    for table in source["requested_tables"]:
        entry = source["tables"][table]
        if audit.get("tables", {}).get(table, {}).get("status") != "passed":
            raise ValueError(f"No passing table audit for {table}.")
        if checksum(folder / f"{table}.csv.zip") != entry["sha256"]:
            raise ValueError(f"Source archive changed after audit: {table}.")
    dictionary = load_dictionary(folder)
    generation = new_run_id()
    parent = normalized_root(paths, run_id)
    parent.mkdir(parents=True, exist_ok=True)
    building = parent / f".{generation}.building"
    final = parent / generation
    cache = paths.data / "cache/normalization"
    cache.mkdir(parents=True, exist_ok=True)
    # Check settings before creating an incomplete output generation.
    processing_config(memory_limit, threads, cache)
    building.mkdir()
    manifest = {"schema_version": PROCESSING_VERSION, "normalization_id": generation,
                "source_run_id": run_id, "provider": "sharadar_direct", "status": "in_progress",
                "source_manifest_sha256": audit["source_manifest_sha256"],
                "audit_report": audit_path.relative_to(paths.root).as_posix(),
                "audit_sha256": checksum(audit_path), "created_at": utc_now(),
                "memory_limit": memory_limit, "threads": threads, "tables": {}}
    write_json(building / "manifest.json", manifest)
    try:
        for table in source["requested_tables"]:
            emit(f"{table}: preparing typed Parquet (memory limit {memory_limit})")
            archive_path = folder / f"{table}.csv.zip"
            expected = audit["tables"][table]
            with tempfile.TemporaryDirectory(prefix=f"{table}-", dir=cache) as temporary:
                temporary = Path(temporary)
                csv_paths = []
                schema = None
                with ZipFile(archive_path) as archive:
                    members = csv_members(archive)
                    if shutil.disk_usage(temporary).free < sum(item.file_size for item in members) + 64 * 1024**2:
                        raise RuntimeError(f"Insufficient free staging space for {table}.")
                    for index, member in enumerate(members):
                        with csv_member(archive, member) as reader:
                            member_schema = build_schema(table, next(reader, []), dictionary)
                        if schema is not None and member_schema.columns != schema.columns:
                            raise ValueError("Source CSV schemas changed after audit.")
                        schema = member_schema
                        # Generated staging names never use paths supplied by the ZIP member.
                        staged = temporary / f"member-{index:05d}.csv"
                        with archive.open(member) as reader, staged.open("wb") as writer:
                            shutil.copyfileobj(reader, writer, length=1024 * 1024)
                        csv_paths.append(staged)
                if schema is None or list(schema.columns) != expected["columns"] or schema.types != expected["types"]:
                    raise ValueError("Schema differs from the passing audit.")
                connection = duckdb.connect(config=processing_config(memory_limit, threads, temporary / "spill"))
                try:
                    # Built-in CSV/Parquet readers only; never auto-download extensions.
                    connection.execute("SET autoinstall_known_extensions=false")
                    connection.execute("SET autoload_known_extensions=false")
                    file_list = "[" + ",".join(literal(path.as_posix()) for path in csv_paths) + "]"
                    columns = "{" + ",".join(f"{literal(name)}:'VARCHAR'" for name in schema.columns) + "}"
                    connection.execute(
                        f"CREATE VIEW source_rows AS SELECT * FROM read_csv({file_list}, "
                        f"header=true, auto_detect=false, columns={columns}, delim=',', "
                        "quote='\"', escape='\"', strict_mode=true, null_padding=false, "
                        "ignore_errors=false, max_line_size=16777216)"
                    )
                    expressions = [typed_expression(name, schema.types[name]) for name in schema.columns]
                    expressions.extend([
                        f"{literal('sharadar_direct')} AS _source_provider",
                        f"{literal(run_id)} AS _source_snapshot",
                        # utc_now() is UTC; store a UTC timestamp without needing pytz for Python reads.
                        f"CAST({literal(manifest['created_at'])} AS TIMESTAMP) AS _normalized_at",
                    ])
                    if schema.date_column:
                        date_expression = f"CAST(NULLIF(TRIM({identifier(schema.date_column)}), '') AS DATE)"
                        expressions.append(f"YEAR({date_expression}) AS _partition_year")
                    query = "SELECT " + ",".join(expressions) + " FROM source_rows"
                    target = building / table
                    if schema.date_column:
                        copy_target = target
                        options = ", PARTITION_BY (_partition_year)"
                    else:
                        target.mkdir()
                        copy_target = target / "part-00000.parquet"
                        options = ""
                    connection.execute(
                        f"COPY ({query}) TO {literal(copy_target.as_posix())} "
                        f"(FORMAT PARQUET, COMPRESSION ZSTD, ROW_GROUP_SIZE 122880{options})"
                    )
                    pattern = (target / "**/*.parquet").as_posix()
                    count = connection.execute(
                        f"SELECT COUNT(*) FROM read_parquet({literal(pattern)}, hive_partitioning=true)"
                    ).fetchone()[0]
                    if count != expected["rows"]:
                        raise ValueError(f"Row count changed during normalization of {table}.")
                finally:
                    connection.close()
            if checksum(archive_path) != source["tables"][table]["sha256"]:
                raise ValueError(f"Source {table} changed during normalization.")
            files = [{"path": path.relative_to(building).as_posix(), "bytes": path.stat().st_size,
                      "sha256": checksum(path)} for path in sorted(target.rglob("*.parquet"))]
            manifest["tables"][table] = {
                "status": "complete", "rows": count, "columns": list(schema.columns),
                "types": schema.types, "units": schema.units, "primary_keys": list(schema.primary_keys),
                "date_column": schema.date_column, "source_sha256": source["tables"][table]["sha256"],
                "files": files,
            }
            write_json(building / "manifest.json", manifest)
            emit(f"{table}: wrote {count:,} rows across {len(files)} Parquet files")
        if checksum(folder / "manifest.json") != manifest["source_manifest_sha256"]:
            raise ValueError("Source manifest changed during normalization.")
        manifest.update(status="complete", completed_at=utc_now())
        write_json(building / "manifest.json", manifest)
        building.rename(final)
    except (Exception, KeyboardInterrupt):
        manifest.update(status="interrupted", interrupted_at=utc_now())
        if building.exists():
            write_json(building / "manifest.json", manifest)
        raise
    emit(f"Normalized: {paths.get_display_uri(final / 'manifest.json')}")
    return final / "manifest.json"

"""Snapshot comparisons: cheap schema/row summaries, optional exact row comparisons."""

from shiny_alpha.core.settings import ProcessingSettings
from shiny_alpha.data.ingestion import checksum
from shiny_alpha.data.normalization import latest_normalization
from shiny_alpha.data.storage.catalog import parquet_pattern
from shiny_alpha.data.storage.engine import duckdb_module, identifier, literal, processing_config


def manifest_difference(old, new):
    before, after = old["tables"], new["tables"]
    tables = {}
    for name in sorted(before.keys() | after.keys()):
        a, b = before.get(name, {}), after.get(name, {})
        tables[name] = {"old_rows": a.get("rows", 0), "new_rows": b.get("rows", 0),
            "row_delta": b.get("rows", 0) - a.get("rows", 0),
            "added_columns": sorted(set(b.get("columns", [])) - set(a.get("columns", []))),
            "removed_columns": sorted(set(a.get("columns", [])) - set(b.get("columns", []))),
            "type_changes": {key: [a["types"][key], b["types"][key]] for key in a.get("types", {}).keys() & b.get("types", {}).keys()
                             if a["types"][key] != b["types"][key]},
            "unit_changes": {key: [a["units"][key], b["units"][key]] for key in a.get("units", {}).keys() & b.get("units", {}).keys()
                             if a["units"][key] != b["units"][key]}}
    return {"old_snapshot": old["source_run_id"], "new_snapshot": new["source_run_id"],
            "old_normalization": old["normalization_id"], "new_normalization": new["normalization_id"],
            "added_tables": sorted(after.keys() - before.keys()), "removed_tables": sorted(before.keys() - after.keys()),
            "tables": tables, "detailed_tables": {},
            "scope": "Schema and registered row-count changes. Historical value revisions are checked only for explicitly requested detailed tables."}


def snapshot_difference(paths, old_snapshot, new_snapshot, *, tables=(), memory_limit=None, threads=None):
    old_path, old = latest_normalization(paths, old_snapshot)
    new_path, new = latest_normalization(paths, new_snapshot)
    hashes = [checksum(path) for path in (old_path, new_path)]
    report = manifest_difference(old, new)
    if tables:
        settings = ProcessingSettings.load(paths)
        import tempfile
        cache = paths.data / "cache/snapshot_diffs"
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as temporary:
            c = duckdb_module().connect(config=processing_config(memory_limit if memory_limit is not None else settings.memory_limit,
                threads if threads is not None else settings.threads, temporary))
            try:
                c.execute("SET autoinstall_known_extensions=false")
                c.execute("SET autoload_known_extensions=false")
                for table in tables:
                    if table not in old["tables"] or table not in new["tables"]:
                        raise ValueError(f"Detailed comparison requires {table} in both snapshots.")
                    keys = old["tables"][table]["primary_keys"]
                    if not keys or keys != new["tables"][table]["primary_keys"]:
                        raise ValueError(f"Compatible nonempty primary keys are required to compare {table}.")
                    columns = sorted(set(old["tables"][table]["columns"]) & set(new["tables"][table]["columns"]))
                    if not set(keys) <= set(columns):
                        raise ValueError("Snapshot key columns changed; explicit migration is required.")
                    for alias, path in (("old_rows", old_path), ("new_rows", new_path)):
                        relative = (path.parent / table).relative_to(paths.root).as_posix() + "/**/*.parquet"
                        pattern = parquet_pattern(paths, relative)
                        c.execute(f"CREATE OR REPLACE TEMP VIEW {alias} AS SELECT TRUE AS _present,"
                                  + ",".join(identifier(name) for name in columns) + f" FROM read_parquet({literal(pattern)},hive_partitioning=true)")
                    join = " AND ".join(f"a.{identifier(key)} IS NOT DISTINCT FROM b.{identifier(key)}" for key in keys)
                    changed = " OR ".join(f"a.{identifier(name)} IS DISTINCT FROM b.{identifier(name)}" for name in columns if name not in keys) or "FALSE"
                    row = c.execute("SELECT COUNT(*) FILTER(WHERE a._present IS NULL),COUNT(*) FILTER(WHERE b._present IS NULL),"
                                    f"COUNT(*) FILTER(WHERE a._present AND b._present AND ({changed})) "
                                    f"FROM old_rows a FULL OUTER JOIN new_rows b ON {join}").fetchone()
                    report["detailed_tables"][table] = dict(zip(("added_rows", "removed_rows", "changed_common_rows"), row))
                    report["detailed_tables"][table]["compared_columns"] = columns
            finally:
                c.close()
    if hashes != [checksum(path) for path in (old_path, new_path)]:
        raise ValueError("A normalized manifest changed during snapshot comparison.")
    report["input_manifest_sha256"] = hashes
    return report

"""Export connection-local Parquet view registrations for external SQL editors."""

from pathlib import Path, PureWindowsPath

from shiny_alpha.core.settings import ProcessingSettings
from shiny_alpha.data.normalization import latest_normalization
from shiny_alpha.data.storage.catalog import parquet_pattern
from shiny_alpha.data.storage.engine import identifier, literal


def project_sql_root(paths, target_platform):
    root = paths.root.resolve()
    if target_platform == "native":
        return root.as_posix()
    if target_platform != "windows":
        raise ValueError("Select native or windows SQL paths.")
    if root.drive:
        return root.as_posix()
    parts = root.parts
    if len(parts) >= 3 and parts[:2] == ("/", "mnt") and len(parts[2]) == 1 and parts[2].isalpha():
        return PureWindowsPath(parts[2].upper() + ":/", *parts[3:]).as_posix()
    raise ValueError("This project is not on a Windows-mounted drive; Windows paths cannot be inferred.")


def export_catalog_sql(paths, snapshot, *, target_platform="native", output=None):
    manifest_path, manifest = latest_normalization(paths, snapshot)
    base = project_sql_root(paths, target_platform)
    settings = ProcessingSettings.load(paths)
    lines = ["-- Shiny Alpha: run this entire script in the SQL connection you will query.",
             "-- TEMP views last only for that connection. No market data is copied and no persistent view is changed.",
             "-- In DBeaver, connection initialization SQL can rerun these registrations after reconnecting.",
             f"-- Snapshot {snapshot}; normalization {manifest['normalization_id']}",
             f"SET memory_limit={literal(settings.memory_limit)};", f"SET threads={settings.threads};", ""]
    for table, entry in sorted(manifest["tables"].items()):
        relative = (manifest_path.parent / table).relative_to(paths.root).as_posix() + "/**/*.parquet"
        parquet_pattern(paths, relative)  # Enforce the same project containment rule as ResearchCatalog.
        lines += ["-- " + table + " columns: " + ", ".join(entry["columns"]),
                  f"CREATE OR REPLACE TEMP VIEW {identifier(table)} AS SELECT * FROM read_parquet({literal(base + '/' + relative)}, hive_partitioning=true);", ""]
    target = Path(output).expanduser().resolve() if output else paths.data / "cache/sql" / f"{snapshot}_{manifest['normalization_id']}_{target_platform}.sql"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines), encoding="utf-8")
    return target

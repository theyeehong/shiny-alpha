"""DuckDB views over immutable Parquet generations, with relocatable registrations."""

from datetime import date
import json
from pathlib import Path
import tempfile

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import checksum
from shiny_alpha.data.normalization import latest_normalization
from shiny_alpha.data.storage.engine import duckdb_module, identifier, literal, processing_config


def catalog_path(paths: ProjectPaths, manifest: dict) -> Path:
    return paths.data / "catalog" / f"sharadar_{manifest['source_run_id']}_{manifest['normalization_id']}.duckdb"


def parquet_pattern(paths: ProjectPaths, relative_glob: str) -> str:
    # The stored path is relative to the project; never trust a catalog to escape it.
    base = relative_glob.removesuffix("/**/*.parquet")
    resolved = (paths.root / base).resolve()
    if not resolved.is_relative_to(paths.data.resolve()):
        raise ValueError("Catalog dataset path is outside the project's data directory.")
    return (resolved / "**/*.parquet").as_posix()


def build_catalog(paths: ProjectPaths, run_id: str, emit=print) -> Path:
    duckdb = duckdb_module()
    manifest_path, manifest = latest_normalization(paths, run_id)
    root = manifest_path.parent
    catalog_folder = paths.data / "catalog"
    catalog_folder.mkdir(parents=True, exist_ok=True)
    target = catalog_path(paths, manifest)
    temporary = target.with_suffix(".building.duckdb")
    if temporary.exists():
        raise ValueError("An unfinished catalog build exists; inspect it before rebuilding.")
    connection = duckdb.connect(str(temporary))
    try:
        connection.execute("SET autoinstall_known_extensions=false")
        connection.execute("SET autoload_known_extensions=false")
        connection.execute(
            "CREATE TABLE datasets (table_name VARCHAR PRIMARY KEY, relative_glob VARCHAR, "
            "row_count BIGINT, source_run_id VARCHAR, normalization_id VARCHAR, "
            "types_json VARCHAR, units_json VARCHAR)"
        )
        connection.execute("CREATE TABLE provenance (normalized_manifest VARCHAR, manifest_sha256 VARCHAR)")
        connection.execute("INSERT INTO provenance VALUES (?, ?)",
                           [manifest_path.relative_to(paths.root).as_posix(), checksum(manifest_path)])
        for table, info in manifest["tables"].items():
            if info.get("status") != "complete":
                raise ValueError(f"Normalized table is not complete: {table}.")
            for file in info["files"]:
                path = (root / file["path"]).resolve()
                if not path.is_relative_to(root.resolve()) or not path.is_file():
                    raise ValueError("Normalized Parquet file is missing or outside its dataset.")
                if path.stat().st_size != file["bytes"]:
                    raise ValueError("Normalized Parquet file size changed.")
                if checksum(path) != file["sha256"]:
                    raise ValueError("Normalized Parquet file checksum changed.")
            relative = (root / table).relative_to(paths.root).as_posix() + "/**/*.parquet"
            pattern = parquet_pattern(paths, relative)
            count = connection.execute(
                f"SELECT COUNT(*) FROM read_parquet({literal(pattern)}, hive_partitioning=true)"
            ).fetchone()[0]
            if count != info["rows"]:
                raise ValueError(f"Catalog row count differs from normalized manifest: {table}.")
            connection.execute("INSERT INTO datasets VALUES (?, ?, ?, ?, ?, ?, ?)",
                               [table, relative, count, run_id, manifest["normalization_id"],
                                json.dumps(info["types"]), json.dumps(info["units"])])
            connection.execute(
                f"CREATE VIEW {identifier(table)} AS SELECT * FROM "
                f"read_parquet({literal(pattern)}, hive_partitioning=true)"
            )
    finally:
        connection.close()
    temporary.replace(target)
    emit(f"Catalog: {paths.get_display_uri(target)}")
    return target


class ResearchCatalog:
    """Use in a context manager; query methods return lazy DuckDB relations."""

    def __init__(self, paths: ProjectPaths, catalog_path: Path, memory_limit="8GB", threads=4):
        self.paths, self.path = paths, catalog_path
        self.connection = None
        self.types = {}
        self.memory_limit, self.threads = memory_limit, threads
        self._temporary = None

    def __enter__(self):
        duckdb = duckdb_module()
        cache = self.paths.data / "cache/catalog_queries"
        cache.mkdir(parents=True, exist_ok=True)
        settings = processing_config(self.memory_limit, self.threads, cache)
        self._temporary = tempfile.TemporaryDirectory(prefix="query-", dir=cache)
        settings["temp_directory"] = self._temporary.name
        try:
            self.connection = duckdb.connect(str(self.path), read_only=True, config=settings)
            self.connection.execute("SET autoinstall_known_extensions=false")
            self.connection.execute("SET autoload_known_extensions=false")
            self.types = {}
            records = self.connection.execute(
                "SELECT table_name, relative_glob, types_json FROM datasets"
            ).fetchall()
            for table, relative, types in records:
                pattern = parquet_pattern(self.paths, relative)
                # TEMP views refresh paths after moving the entire project directory.
                self.connection.execute(
                    f"CREATE TEMP VIEW {identifier(table)} AS SELECT * FROM "
                    f"read_parquet({literal(pattern)}, hive_partitioning=true)"
                )
                self.types[table] = json.loads(types)
            return self
        except Exception:
            self.__exit__()
            raise

    def __exit__(self, *args):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None

    def prices(self, tickers: list[str], start: date, end: date, table="stocks"):
        if self.connection is None:
            raise RuntimeError("Open ResearchCatalog with a context manager first.")
        if table not in {"stocks", "funds"} or table not in self.types:
            raise ValueError("Select an available stocks or funds table.")
        if not tickers or start > end:
            raise ValueError("Provide tickers and an ordered date range.")
        placeholders = ",".join("?" for _ in tickers)
        return self.connection.sql(
            f"SELECT * FROM {identifier(table)} WHERE ticker IN ({placeholders}) "
            "AND date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) ORDER BY ticker, date",
            params=[*tickers, start, end],
        )

    def fundamentals_asof(self, decision_date: date, dimension="ARQ", tickers: list[str] | None = None):
        """Latest as-reported row before the decision DATE, excluding same-day filings.

        This is a conservative date-level filing cutoff, not a reconstruction of
        intraday vendor availability or historical trading eligibility.
        """
        if self.connection is None:
            raise RuntimeError("Open ResearchCatalog with a context manager first.")
        if dimension not in {"ARQ", "ARY", "ART"} or "fundamentals" not in self.types:
            raise ValueError("Select an available as-reported fundamentals dimension.")
        filing = "date" if "date" in self.types["fundamentals"] else "datekey"
        filters = [f"{identifier(filing)} < CAST(? AS DATE)", "dimension = ?"]
        parameters = [decision_date, dimension]
        if tickers is not None:
            if not tickers:
                raise ValueError("Ticker filter cannot be empty.")
            filters.append("ticker IN (" + ",".join("?" for _ in tickers) + ")")
            parameters.extend(tickers)
        return self.connection.sql(
            "SELECT * FROM fundamentals WHERE " + " AND ".join(filters) +
            f" QUALIFY ROW_NUMBER() OVER (PARTITION BY ticker ORDER BY {identifier(filing)} DESC)=1",
            params=parameters,
        )

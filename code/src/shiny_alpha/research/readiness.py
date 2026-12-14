"""Offline diagnostics before interpreting a normalized snapshot as research inputs."""

from datetime import date, datetime
import json
import math
from pathlib import Path

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.data.normalization import latest_normalization
from shiny_alpha.data.security_master import create_equity_identity_map
from shiny_alpha.data.storage.catalog import ResearchCatalog, catalog_path
from shiny_alpha.data.storage.engine import identifier


REQUIRED = {
    "stocks": {"ticker", "date", "open", "high", "low", "close", "volume", "closeadj", "closeunadj"},
    "tickers": {"table", "ticker", "permaticker", "isdelisted", "firstpricedate", "lastpricedate"},
    "actions": {"ticker", "date", "action"},
}


def safe_scalar(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def query_rows(connection, query: str, parameters=None) -> list[dict]:
    result = connection.execute(query, parameters or [])
    names = [item[0] for item in result.description]
    return [dict(zip(names, map(safe_scalar, row))) for row in result.fetchall()]


def check_files(folder: Path, manifest: dict, verify_hashes: bool) -> dict:
    checked, checked_bytes = 0, 0
    for table, info in manifest["tables"].items():
        if info.get("status") != "complete":
            raise ValueError(f"Incomplete normalized table: {table}.")
        if not info.get("files"):
            raise ValueError(f"No normalized files registered for {table}.")
        expected = set()
        for entry in info["files"]:
            path = (folder / entry["path"]).resolve()
            table_root = (folder / table).resolve()
            if not path.is_relative_to(table_root) or not path.is_file():
                raise ValueError(f"Missing or out-of-scope normalized file for {table}.")
            expected.add(path)
            if path.stat().st_size != entry["bytes"]:
                raise ValueError(f"Normalized file size changed: {table}.")
            if verify_hashes and checksum(path) != entry["sha256"]:
                raise ValueError(f"Normalized file SHA-256 changed: {table}.")
            checked += 1
            checked_bytes += entry["bytes"]
        actual = {path.resolve() for path in (folder / table).rglob("*.parquet")}
        if actual != expected:
            raise ValueError(f"Unregistered/missing Parquet files found in {table}.")
    return {"files": checked, "bytes": checked_bytes, "sha256_verified": verify_hashes}


def inspect_catalog(catalog: ResearchCatalog, manifest: dict, benchmark: str, report: dict, emit):
    connection = catalog.connection
    for table, required in REQUIRED.items():
        missing = required - set(catalog.types.get(table, {}))
        if missing:
            report["errors"].append(f"Missing required fields in {table}: {', '.join(sorted(missing))}")
    if report["errors"]:
        return

    registrations = query_rows(connection, "SELECT table_name, row_count, source_run_id, normalization_id FROM datasets")
    if {item["table_name"] for item in registrations} != set(manifest["tables"]):
        report["errors"].append("Catalog table registrations differ from the normalized manifest.")
        return
    for record in registrations:
        if (record["source_run_id"] != manifest["source_run_id"] or
                record["normalization_id"] != manifest["normalization_id"] or
                record["row_count"] != manifest["tables"][record["table_name"]]["rows"]):
            report["errors"].append("Catalog generation, source or registered row counts do not match.")
            return

    emit("Comparing stock price coverage and equity security identities")
    connection.execute(
        "CREATE TEMP TABLE price_coverage AS SELECT ticker, MIN(date) AS first_price, "
        "MAX(date) AS last_price, COUNT(*) AS observations FROM stocks GROUP BY ticker"
    )
    identities = create_equity_identity_map(connection, set(catalog.types["tickers"]),
                                             price_coverage="price_coverage")
    report["resolved_metadata_aliases"] = query_rows(connection,
        f'SELECT price_ticker,metadata_ticker,security_id,first_price,last_price FROM "{identities.aliases}" ORDER BY price_ticker')
    collisions = query_rows(connection, f'SELECT * FROM "{identities.collisions}" ORDER BY security_id')
    report["multiple_priced_labels_per_identity"] = collisions
    if collisions:
        report["errors"].append("Multiple priced symbols share a permanent identity; consolidate their histories explicitly.")
    report["price_coverage"] = query_rows(connection,
        "SELECT COUNT(*) AS securities, MIN(first_price) AS first_date, MAX(last_price) AS last_date, "
        "COUNT(*) FILTER (WHERE observations >= 253) AS securities_with_253_observations FROM price_coverage")[0]
    report["metadata_table_values"] = query_rows(connection,
        'SELECT "table" AS source_table, COUNT(*) AS rows FROM tickers GROUP BY "table" ORDER BY "table"')

    missing = "FROM price_coverage p LEFT JOIN equity_metadata m USING(ticker) WHERE m.ticker IS NULL"
    ambiguous = "FROM price_coverage p JOIN equity_metadata m USING(ticker) WHERE m.identities <> 1"
    report["identity_checks"] = {}
    for name, condition, message in (
        ("prices_without_equity_metadata", missing, "Some stock price tickers have no equity metadata mapping."),
        ("ambiguous_security_ids", ambiguous, "Some priced tickers map to multiple permanent security IDs."),
    ):
        count = connection.execute("SELECT COUNT(*) " + condition).fetchone()[0]
        report["identity_checks"][name] = {
            "count": count, "examples": query_rows(connection, "SELECT p.ticker " + condition + " ORDER BY p.ticker LIMIT 10")}
        if count:
            report["errors"].append(message)

    metadata_only = connection.execute(
        "WITH metadata_ids AS (SELECT DISTINCT security_id FROM equity_metadata WHERE identities=1), "
        "priced_ids AS (SELECT DISTINCT m.security_id FROM price_coverage p JOIN equity_metadata m USING(ticker) WHERE m.identities=1) "
        "SELECT COUNT(*) FROM metadata_ids m LEFT JOIN priced_ids p USING(security_id) WHERE p.security_id IS NULL"
    ).fetchone()[0]
    report["identity_checks"]["metadata_without_prices"] = metadata_only
    report["identity_checks"]["metadata_without_prices_basis"] = "permanent_security_id"
    if metadata_only:
        report["warnings"].append("Some equity metadata records have no price observations; review coverage before defining the universe.")

    coverage_where = (
        "FROM price_coverage p JOIN equity_metadata m USING(ticker) "
        "WHERE (m.metadata_first IS NOT NULL AND p.first_price <> m.metadata_first) "
        "OR (m.metadata_last IS NOT NULL AND p.last_price <> m.metadata_last)"
    )
    coverage_count = connection.execute("SELECT COUNT(*) " + coverage_where).fetchone()[0]
    report["metadata_date_mismatches"] = {
        "count": coverage_count,
        "examples": query_rows(connection,
            "SELECT p.ticker, p.first_price, m.metadata_first, p.last_price, m.metadata_last " +
            coverage_where + " ORDER BY p.ticker LIMIT 10"),
    }
    if coverage_count:
        report["warnings"].append("Observed first/last prices differ from some metadata dates; investigate coverage and publication timing.")

    emit("Checking executable prices, adjustment fields and volume")
    close_fields = ("close", "closeadj", "closeunadj")
    bad_closes = " OR ".join(f"({identifier(name)} IS NULL OR NOT isfinite({identifier(name)}) OR {identifier(name)} <= 0)"
                             for name in close_fields)
    report["price_inputs"] = query_rows(connection,
        f"SELECT COUNT(*) AS rows, COUNT(*) FILTER (WHERE {bad_closes}) AS unusable_close_rows, "
        "COUNT(*) FILTER (WHERE volume IS NULL OR NOT isfinite(volume) OR volume < 0) AS unusable_volume_rows, "
        "COUNT(*) FILTER (WHERE open IS NULL OR NOT isfinite(open) OR open <= 0) AS unusable_open_rows, "
        "COUNT(*) FILTER (WHERE high < low) AS inverted_high_low_rows FROM stocks")[0]
    if any(value for name, value in report["price_inputs"].items() if name != "rows"):
        report["warnings"].append("Some rows cannot be used directly for ranking, liquidity filters or simulated fills; define an explicit handling policy.")

    connection.execute(
        "CREATE TEMP TABLE delisted_identity_coverage AS "
        "WITH m AS (SELECT security_id,MAX(metadata_last) AS metadata_last FROM equity_metadata "
        "WHERE marked_delisted AND identities=1 GROUP BY security_id), "
        "p AS (SELECT e.security_id,MIN(p.ticker) AS ticker,MAX(p.last_price) AS last_price "
        "FROM price_coverage p JOIN equity_metadata e USING(ticker) WHERE e.identities=1 GROUP BY e.security_id) "
        "SELECT m.security_id,p.ticker,p.last_price,m.metadata_last FROM m LEFT JOIN p USING(security_id)"
    )
    report["delisted_price_coverage"] = query_rows(connection,
        "SELECT COUNT(*) AS metadata_securities,COUNT(ticker) AS securities_with_prices FROM delisted_identity_coverage")[0]
    report["delisted_price_coverage"]["examples"] = query_rows(connection,
        "SELECT ticker,security_id,last_price,metadata_last FROM delisted_identity_coverage ORDER BY security_id LIMIT 10")
    if report["delisted_price_coverage"]["metadata_securities"]:
        report["warnings"].append("Delisted securities are retained. Their terminal price, liquidation or acquisition proceeds still need a backtest policy; a final quoted price is not automatically a realizable exit.")

    report["corporate_action_inventory"] = query_rows(connection,
        "SELECT action, COUNT(*) AS rows, MIN(date) AS first_date, MAX(date) AS last_date "
        "FROM actions GROUP BY action ORDER BY action")
    if "contraticker" in catalog.types["actions"]:
        report["corporate_action_counterparty_rows"] = connection.execute(
            "SELECT COUNT(*) FROM actions WHERE contraticker IS NOT NULL"
        ).fetchone()[0]

    if "funds" in catalog.types:
        required = {"ticker", "date", "closeadj"}
        if not required <= set(catalog.types["funds"]):
            report["errors"].append("Funds table lacks the fields needed to inspect the benchmark.")
        else:
            report["benchmark"] = {"ticker": benchmark, **query_rows(connection,
                "SELECT COUNT(*) AS rows, MIN(date) AS first_date, MAX(date) AS last_date, "
                "COUNT(*) FILTER (WHERE closeadj IS NULL OR NOT isfinite(closeadj) OR closeadj<=0) AS unusable_close_rows "
                "FROM funds WHERE ticker=?", [benchmark])[0]}
            if not report["benchmark"]["rows"]:
                report["warnings"].append(f"No {benchmark} fund price observations found for the proposed benchmark.")
            elif report["benchmark"]["unusable_close_rows"]:
                report["warnings"].append("The benchmark has unusable adjusted-close observations.")
    else:
        report["warnings"].append("No funds dataset is registered; benchmark coverage was not checked.")

    if "fundamentals" in catalog.types:
        types = catalog.types["fundamentals"]
        filing = "date" if "date" in types else "datekey"
        if {filing, "dimension", "reportperiod"} <= set(types):
            report["fundamental_dimensions"] = query_rows(connection,
                f"SELECT dimension, COUNT(*) AS rows, MIN({identifier(filing)}) AS first_date, "
                f"MAX({identifier(filing)}) AS last_date FROM fundamentals GROUP BY dimension ORDER BY dimension")
            earlier = connection.execute(
                f"SELECT COUNT(*) FROM fundamentals WHERE dimension IN ('ARQ','ARY','ART') "
                f"AND {identifier(filing)} < reportperiod"
            ).fetchone()[0]
            report["as_reported_rows_before_reportperiod"] = earlier
            if earlier:
                report["warnings"].append("Some as-reported filing dates precede report periods; inspect their availability semantics.")


def research_check(paths: ProjectPaths, run_id: str, benchmark="SPY", verify_hashes=False,
                   memory_limit="8GB", threads=4, emit=print) -> Path:
    normalized_path, manifest = latest_normalization(paths, run_id)
    output = paths.data / "experiments/research_checks" / run_id / new_run_id()
    output.mkdir(parents=True)
    report_path = output / "research_check.json"
    report = {"schema_version": 1, "source_run_id": run_id,
              "normalization_id": manifest["normalization_id"], "created_at": utc_now(),
              "normalized_manifest_sha256": checksum(normalized_path), "errors": [], "warnings": [],
              "scope": "normalized consistency checks; not a complete backtest-readiness certificate",
              "remaining_research_policies": [
                  "historical universe eligibility, ticker-change and security identity rules",
                  "delisting outcomes, missing sessions and terminal proceeds",
                  "trading-calendar continuity and point-in-time availability assumptions",
                  "adjustment conventions for signals, execution and dividend accounting",
              ]}
    try:
        emit("Checking normalized file registrations and integrity")
        report["integrity"] = check_files(normalized_path.parent, manifest, verify_hashes)
        path = catalog_path(paths, manifest)
        if not path.is_file():
            raise ValueError(f"Catalog is missing. Run: shiny-alpha catalog {run_id}")
        with ResearchCatalog(paths, path, memory_limit, threads) as catalog:
            provenance = query_rows(catalog.connection, "SELECT normalized_manifest, manifest_sha256 FROM provenance")
            if (len(provenance) != 1 or provenance[0]["manifest_sha256"] != report["normalized_manifest_sha256"] or
                    provenance[0]["normalized_manifest"] != normalized_path.relative_to(paths.root).as_posix()):
                raise ValueError("Catalog provenance differs from the current normalized generation; rebuild the catalog.")
            inspect_catalog(catalog, manifest, benchmark, report, emit)
        if checksum(normalized_path) != report["normalized_manifest_sha256"]:
            report["errors"].append("Normalized manifest changed during research checks.")
    except Exception as error:
        report["errors"].append(f"{type(error).__name__}: {error}")
    report.update(status="failed" if report["errors"] else "passed", completed_at=utc_now())
    write_json(report_path, report)
    summary_path = output / "research_check.md"
    lines = ["# Normalized research checks", "", f"Snapshot: `{run_id}`", "",
             f"Normalization: `{manifest['normalization_id']}`", "",
             f"Structural checks: **{report['status'].upper()}**", ""]
    for title, notes in (("Errors", report["errors"]), ("Warnings", report["warnings"]),
                         ("Remaining research policies", report["remaining_research_policies"])):
        if notes:
            lines.extend([f"## {title}", "", *[f"- {note}" for note in notes], ""])
    for key in ("integrity", "price_coverage", "identity_checks", "metadata_date_mismatches",
                "price_inputs", "delisted_price_coverage", "benchmark", "corporate_action_inventory",
                "resolved_metadata_aliases", "multiple_priced_labels_per_identity"):
        if key in report:
            lines.extend([f"## {key.replace('_', ' ')}", "", "```json", json.dumps(report[key], indent=2), "```", ""])
    summary_path.write_text("\n".join(lines), encoding="utf-8")
    for error in report["errors"]:
        emit(f"ERROR: {error}")
    emit(f"Research checks {report['status']} ({len(report['warnings'])} warnings): {paths.get_display_uri(report_path)}")
    emit(f"Readable report: {paths.get_display_uri(summary_path)}")
    return report_path

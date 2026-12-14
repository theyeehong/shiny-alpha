# Offline audit, normalization and catalog

These commands run against files already on your computer. They do not read `.env`, instantiate the API client, request credentials or contact Sharadar.

## Install and test inside Ubuntu

From your existing `code/` directory:

```bash
source venv-linux/bin/activate
python -m pip install -e '.[research]'
python -m unittest discover -s tests -v
```

The research extra pins DuckDB 2.0.0. Downloading and auditing remain standard-library commands. Parquet conversion and catalog queries use DuckDB. All tests use synthetic data or mocked provider connections; no paid data or API key is required.

## Audit your completed snapshot

Set the ID to the name of your completed folder under `data/raw/sharadar/snapshots/`:

```bash
SNAPSHOT_ID="20261117T101257Z_b57cef2a"
shiny-alpha audit "$SNAPSHOT_ID"
```

The default audit checks exactly the tables requested in the original download manifest, including the configured ten-table scope. The optional `--require-all` flag is only for snapshots intentionally containing all 14 Bundle tables, including the four investor tables. An incomplete or locked snapshot fails, so wait for the download to complete before auditing.

Outputs:

```text
data/experiments/data_audits/<SNAPSHOT_ID>/<AUDIT_ID>/
|-- audit.json
`-- audit.md
```

Checks cover download status, full-history request scope, archive sizes and SHA-256, streamed CSV/CRC integrity, row widths, required columns, row counts, missing values, date/numeric/Boolean conversions, exact duplicate primary keys and date ranges. Primary keys come from the provider descriptions, with documented core fallbacks. Duplicate checks compare the typed key values that normalization will store, including numeric-format equivalence.

Leading-zero identifiers remain text. Nullable corporate-action counterparty keys are allowed. Fundamental dimension counts and delisted equity counts are reported; an equity snapshot with no delisted equities in its supplied ticker metadata fails. This does not establish complete delisting price outcomes or historical trading eligibility.

The audit streams original ZIP members without extracting them. It batches up to 50,000 keys into a temporary disk-backed SQLite database. Memory also holds small sets of distinct security identifiers and bounded error samples. Full-history duplicate sorting can take time and temporary disk space. Progress is printed each million rows.

Exit code 0 means the audit passed; 1 means findings failed the audit; 2 means the command could not run. Read both the warnings and errors in the report. Price anomalies and unknown field types are reported for review; they are not silently discarded or automatically repaired.

## Normalize and build the catalog

Only after the latest audit passes:

```bash
shiny-alpha normalize "$SNAPSHOT_ID" --memory-limit 8GB --threads 4
```

The command uses the latest audit for that snapshot, checks its processing version and source manifest hash, and verifies source archives have not changed. A more recent failed audit blocks an older pass.

Each table is staged separately under `data/cache/normalization/`, with bounded copy buffers. DuckDB writes Zstandard-compressed Parquet using the configured memory limit and disk spill space. Date-based tables are partitioned by year; snapshot metadata tables are not. Temporary CSV staging is removed after each table. Allow enough disk space for the largest uncompressed table, Parquet output and spill files.

```text
data/normalized/sharadar/<SNAPSHOT_ID>/<NORMALIZATION_ID>/
|-- manifest.json
|-- stocks/_partition_year=2020/*.parquet
|-- fundamentals/_partition_year=2020/*.parquet
|-- tickers/part-00000.parquet
`-- ...
```

The transformation preserves all source rows and columns. Column names are trimmed and lowercased; whitespace-only values become null, and surrounding value whitespace is trimmed. Declared calendar dates become DATE, recognized numeric measures become DOUBLE, and Y/N flags become BOOLEAN. Identifiers stay VARCHAR, including `permaticker`, investor IDs, tickers and SIC codes. Unknown fields are retained as VARCHAR and reported. Source units are retained in the manifest, without rescaling millions, thousands or currency fields. Numeric measures use floating-point representation; this is not a broker cash-accounting schema.

All fundamental AR/MR dimensions remain in storage. The filing-date field retains its source name (`date` or legacy `datekey`); `reportperiod` and `calendardate` are not substituted for it. Equity and fund prices remain separate. Split-adjusted, fully adjusted and unadjusted close fields are preserved independently, without inventing adjusted OHLC series.

Each row adds `_source_provider`, `_source_snapshot` and `_normalized_at` (a UTC TIMESTAMP). Date-partitioned views also expose `_partition_year`. The manifest records source/audit hashes, column types, source units, counts and per-file hashes. Row counts are verified against the audit before publication. The complete generation is published only after all requested tables succeed.

Interrupted builds remain hidden as `.<NORMALIZATION_ID>.building` with an interrupted manifest and are excluded from catalogs. Rerunning creates a fresh generation; it does not overwrite prior complete generations. This first normalization implementation does not resume partial generations. Investigate failures before manually removing an incomplete generation.

On completion, `normalize` also builds:

```text
data/catalog/sharadar_<SNAPSHOT_ID>_<NORMALIZATION_ID>.duckdb
```

The database registers Parquet views, dataset row counts and lineage. It verifies normalized file sizes/hashes and row counts. It does not copy the full dataset into DuckDB tables.

To rebuild a catalog for the latest completed generation:

```bash
shiny-alpha catalog "$SNAPSHOT_ID"
```

## Reusable queries

```python
from datetime import date

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.storage.catalog import ResearchCatalog

paths = ProjectPaths.discover()
catalog_path = paths.data / "catalog" / "YOUR_CATALOG_FILENAME.duckdb"

with ResearchCatalog(paths, catalog_path) as catalog:
    prices = catalog.prices(
        ["AAPL", "MSFT"], date(2020, 1, 1), date(2020, 12, 31)
    )
    print(prices.limit(10).fetchall())

    financials = catalog.fundamentals_asof(
        date(2020, 5, 15), dimension="ARQ", tickers=["AAPL"]
    )
    print(financials.fetchall())
```

Relations must be consumed inside the context manager; limit large queries before fetching them into Python. The as-of helper permits ARQ, ARY and ART and excludes same-day filings. It is a conservative filing-date query, not an intraday vendor-availability model or an eligibility filter. The metadata's present-day `isdelisted` flag is never used to remove securities from historical prices.

Catalog registrations are stored relative to the project. `ResearchCatalog` refreshes temporary views against the current project location, so moving the entire project is supported. For direct queries in an external DuckDB client after moving, rebuild the catalog to refresh its persisted view paths.

Raw ZIPs are unchanged. Git ignores all generated audit, cache, normalized and catalog contents. Cross-table historical eligibility, delisting-return treatment and trading-calendar continuity remain subsequent research checks before backtesting.

After normalization, run [the research consistency checks](research_checks.md).

Implementation references: [DuckDB CSV options](https://duckdb.org/docs/2.0/data/csv/overview), [partitioned Parquet writes](https://duckdb.org/docs/2.0/data/partitioning/partitioned_writes), [Python API](https://duckdb.org/docs/2.0/clients/python/overview).

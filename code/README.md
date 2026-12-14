# Shiny Alpha v3

A local-first quantitative equity research platform targeting native Ubuntu and Python.

The [SOXL overnight strategy](docs/strategies/soxl_overnight.md) buys each regular close
and exits at the next open using an explicit ETF basket and shared fee/accounting
components. The [SOXL down-day overnight strategy](docs/strategies/soxl_overnight_down_day.md)
enters only after a negative regular session. See [strategy documentation](docs/strategies/README.md)
for all strategy guides.

Use `shiny-alpha data-pipeline` for a new full-history download followed by
audit, normalization, catalog, research checks and full-history preflight.
Use `--snapshot SNAPSHOT_ID` to validate existing local data without downloading.
See [pipeline commands and resume](docs/data_pipeline.md) and
[reviewed corporate actions](docs/action_reviews.md).

Use `shiny-alpha fred-pipeline` separately for monthly FRED/ALFRED macro data
with vintage history. See the [FRED/ALFRED pipeline](docs/fred_pipeline.md).
Both refresh commands support `--keep-snapshots` to skip automatic cleanup.

System controls, daily accounting replay, processing/publication, experiment
annotations/comparisons, SQL-editor exports and offline manual-order drafts are
documented in [system workflows](docs/system_workflows.md). Start with
`shiny-alpha engine-check` and `shiny-alpha reconcile SNAPSHOT --run latest`.

Saved completed backtests can be visualized with `shiny-alpha report SNAPSHOT`.
Install the optional `reports` extra; see [PDF reports](docs/pdf_reports.md).

The direct Sharadar downloader, offline data audit, Parquet normalization, DuckDB catalog, research checks and momentum research backtest are implemented. Equal-weight and inverse-volatility construction share the same simulation engine. Frozen strategies support historical extensions and manual month-end order drafts. See [downloading](docs/downloading.md), [processing](docs/processing.md), [research checks](docs/research_checks.md), [backtesting](docs/strategies/momentum.md) and [manual deployment](docs/system_workflows.md#manual-deployment-preparation).

## Repository layout

```text
shiny-alpha/
|-- .gitignore
|-- code/
|   |-- README.md
|   |-- configs/
|   |-- src/shiny_alpha/
|   |-- notebooks/
|   |-- tests/
|   `-- docs/
|       `-- strategies/
`-- data/
    |-- raw/
    |-- normalized/
    |-- catalog/
    |-- cache/
    |-- experiments/
    `-- deployment/
```

Run project commands from `shiny-alpha/code/`. Package metadata lives in `code/`; downloading and auditing use the standard library. Install `.[research]` for Parquet normalization and DuckDB queries. Git's intended root is the outer `shiny-alpha/` directory.

Git tracks the code, configuration, documentation and empty directory placeholders. The root `.gitignore` excludes generated contents of `data/`, local credentials, environments and caches. Small synthetic test fixtures belong under `code/tests/fixtures/` and remain version-controlled.

## Confirmed requirements

- US stocks with historical delisted-security coverage; eligibility must be evaluated at each historical date.
- Sharadar Bundle, full available history, with credentials supplied later.
- Download original prices, fundamentals, security metadata and corporate actions locally before research.
- Long-only momentum first, with additional signals and strategies supported later.
- Initial capital: USD 5,000.
- Moomoo Malaysia fee modelling and manual order submission initially; future execution adapters may be added.
- Target computer: Ubuntu, 32 GB RAM and approximately 1.5 TB free space.
- Yahoo Finance data for source comparisons and potential ongoing inputs after Sharadar cancellation. Fundamental compatibility must be validated separately.

## Paths

Use `pathlib.Path` throughout the application. Discover the project location rather than hardcoding a home directory, drive letter or `/mnt/` prefix. The default data directory is the sibling `data/` folder. Standard Python converts a resolved path to a file URI using `path.resolve().as_uri()`.

The shared helper in `code/src/shiny_alpha/core/paths.py` discovers the project independently of the working directory:

```python
from shiny_alpha.core.paths import ProjectPaths

paths = ProjectPaths.discover()
raw_directory = paths.raw
raw_uri = paths.get_uri(raw_directory)
```

The helper ultimately uses `.resolve().as_uri()`. Installed-package support uses `SHINY_ALPHA_PROJECT_ROOT` or an explicit project root when outside the source checkout.

## Architecture

See [docs/architecture.md](docs/architecture.md) for module responsibilities and research boundaries.

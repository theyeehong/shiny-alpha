# One-command data acquisition and validation

Run from `code/` with `venv-linux` activated. Your existing local Sharadar key
is used only when a download is needed. No key belongs in a command, report or
chat. This workflow does not run strategies or submit orders.

```bash
# New full-history snapshot, all configured tables, and all local checks:
shiny-alpha data-pipeline

# Optional resource overrides:
shiny-alpha data-pipeline --memory-limit 8GB --threads 8

# Refresh and publish without deleting superseded snapshots:
shiny-alpha data-pipeline --keep-snapshots

# Existing download: no network, no credential loading, reuse valid normalization:
shiny-alpha data-pipeline --snapshot "$SNAPSHOT_ID"

# Continue the workflow printed before downloading began:
shiny-alpha data-pipeline --resume WORKFLOW_ID

# Keep a validated candidate without changing the current-data pointer:
shiny-alpha data-pipeline --snapshot "$SNAPSHOT_ID" --no-publish

# Any warning prevents publication and returns a nonzero exit status:
shiny-alpha data-pipeline --snapshot "$SNAPSHOT_ID" --strict
```

The workflow ID, raw snapshot ID and local processing ID are different IDs.
Always use the **Data-pipeline ID** with `data-pipeline --resume`. Resume skips
completed verified download tables; an interrupted table is downloaded again,
rather than claiming byte-range resume. Completed local processing rechecks
hashes and can reuse a passing audit and matching complete Parquet generation.
It reruns the research check and preflight. A hard-killed download can leave a
lock; follow the existing [download lock instructions](downloading.md) only
after confirming no writer is active.

Resume retains the workflow's benchmark, strictness and publication policy
unless explicitly overridden; omitting `--strict` or `--no-publish` on resume
does not relax them. To adopt a reviewed strict-mode candidate with warnings,
start a new `data-pipeline --snapshot SNAPSHOT_ID` workflow without `--strict`.
Resource overrides may be changed when resuming. Original download table
settings remain pinned to the interrupted download.

`configs/data/sharadar.toml` selects the download tables. The full pipeline
requires these ten: descriptions, tickers, actions, stocks, fundamentals,
daily, events, sp500, funds and metrics. Additional subscribed tables are
allowed when configured; investor holdings/insiders tables are optional.
Full available history is requested without active-only, ticker, date or
fundamental-dimension filters. A fresh invocation downloads a new bulk
snapshot; it is not an incremental update API. For an alternative config:

```bash
shiny-alpha --config configs/data/sharadar.toml data-pipeline
```

The order is:

1. Download, ZIP/CRC/header validation and per-file SHA-256.
2. Rehash raw archives; audit every CSV, schema, values and keys.
3. Normalize or verify/reuse matching Parquet; build/reuse the DuckDB catalog.
4. Research checks with normalized-file hashes, identities, coverage, price
   usability, benchmark and available fundamental checks.
5. Preflight across the benchmark's available history, starting at its second
   session so preceding-session prices are available to the market adapter.
   It inventories unsupported actions, unresolved terminal outcomes, stale
   price candidates and unexplained price factors across all stock rows in
   that interval. Coverage outside the benchmark calendar is not certified.
6. Compare schemas/units with the published generation; atomically update
   `data/catalog/current.json` after passing required checks. On successful
   publication, the pipeline updates literal `SNAPSHOT_ID` assignments in
   `code/TLDR.md` when that file is present. The FRED pipeline and
   `--no-publish` runs leave those assignments alone.

Reports are saved under `data/experiments/data_pipelines/WORKFLOW_ID/`:
`pipeline.json`, `preflight.json` and, when a previous publication exists,
`snapshot_difference.json`. The pipeline report links the download snapshot
and detailed local processing, audit and research reports. It records stage
timings, code/runtime provenance, normalization hash and action-review policy
hash. Downloads never serialize upstream exception messages that could carry
credentials.

After a successful download and publication, older completed, processed
Sharadar snapshots may be removed if the replacement covers their tables.
Cleanup removes their raw archives, normalized Parquet and corresponding
DuckDB catalogs. It preserves snapshots used by saved backtests, incomplete
downloads/normalizations, and newer snapshots. Experiment reports are kept.
Use `--keep-snapshots` for a refresh where you want to keep all older inputs
(for example, to compare snapshots). That policy is retained on resume.
Offline `--snapshot` and `--no-publish` workflows never prune. Avoid running
standalone audit/normalize/catalog or SQL tools against an old unreferenced
snapshot while refreshing, or use `--keep-snapshots`.
Resuming an older download cannot replace a newer published download.

Default behavior distinguishes required failures from review warnings.
`structural_checks_passed` means the stages finished without warnings.
`ready_with_review_items` means required checks passed and the report lists
review items from the audit, research check or preflight. Either can publish
by default; `--strict` blocks publication on **any** warning. Delisted-security
coverage itself generates a research-policy warning, so strict mode can block
even a dataset without corrupt files. It does not silently ignore warnings.
Failed checks, source hash changes and incompatible publication schemas leave
the published pointer unchanged. `--no-publish` also leaves it unchanged.

A published snapshot is available for research; it does not guarantee every
backtest completes. A strategy that holds an unresolved security/action still
stops. Raw prices, acquisitions and liquidation proceeds are never invented to
make a run pass. See [reviewed actions](action_reviews.md).

After completion, use the printed raw snapshot ID:

```bash
shiny-alpha backtest NEW_SNAPSHOT_ID \
  --universe sp500 --strategy momentum --allocation inverse_volatility
```

Backtests still require an explicit snapshot, universe, strategy and allocation.
`current.json` records publication; it does not silently change explicit
backtest snapshot selection. The older `process SNAPSHOT_ID` remains a local
audit/normalize/catalog/research workflow without acquisition or full preflight.

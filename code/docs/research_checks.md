# Research checks after normalization

This command reads your completed normalized snapshot and its catalog. It does not download data, read `.env`, require a key, or re-normalize existing files. The configured ten-table scope is supported; the four investor tables are not required.

From `code/`:

```bash
source venv-linux/bin/activate
python -m unittest discover -s tests -v

SNAPSHOT_ID="20261201T083426Z_486bf717"
shiny-alpha research-check "$SNAPSHOT_ID" --verify-hashes --memory-limit 8GB --threads 4
```

Replace the snapshot ID if you normalized a different run. Install the research extra with `python -m pip install -e '.[research]'`.

## Checks and outputs

Outputs are versioned under:

```text
data/experiments/research_checks/<SNAPSHOT_ID>/<CHECK_ID>/
|-- research_check.json
`-- research_check.md
```

The command prints encoded Windows-facing file links for mounted Windows drives, preserving native paths internally. Open the readable Markdown report first; JSON contains the structured counts and examples.

The checks cover:

- Normalized file registration, sizes, extra/missing Parquet files and optional SHA-256 verification. `--verify-hashes` checks all normalized file hashes and may take time on full-history data.
- Agreement between catalog lineage, registered row counts and the normalized generation.
- Required fields for equity prices, metadata and corporate actions.
- Stock price tickers missing from equity metadata, and priced tickers mapping to more than one permanent ID. Both are structural errors; no ambiguous join is silently chosen.
- Verified label aliases are reconciled by a shared identity lookup; the report lists each price ticker, metadata ticker and permanent ID.
- Observed first/last price dates versus source metadata dates, with examples of differences.
- Missing, non-finite or nonpositive close/open inputs, invalid volume, and inverted high/low rows, retained for review rather than removed.
- Delisted security price coverage and final observation dates. Current delisted flags are used for diagnostics, never to exclude historical securities.
- Corporate-action types, date ranges and counterparty-link counts, without inventing event semantics.
- SPY fund price coverage by default (`--benchmark` selects another ticker), and adjusted-close input issues.
- Fundamental dimension coverage and unusual filing-date/report-period ordering when fundamentals are present.

Queries use the configured DuckDB memory limit and threads, with disk spill under `data/cache/catalog_queries/`. Temporary query files are cleaned up when the connection closes.

## Interpreting the report

Exit code 0 means the structural checks passed, 1 means the report found structural errors, and 2 means the command could not start. Warnings remain in a passing report. Read their counts and examples; passing does not certify that all observations are suitable for backtesting.

The following require explicit research/backtest policies rather than assumptions from this check:

- Historical listing eligibility, share-class treatment and ticker-change identity rules.
- Terminal proceeds and delisting returns, including acquisitions and liquidations. A last quoted price is not automatically an executable exit.
- Missing trading sessions, IPO warm-up periods and benchmark overlap.
- Adjustment conventions for momentum, trading prices, splits, dividend cash flows and slippage.
- Fundamental availability by decision date; the existing as-of helper excludes same-day filings but does not reconstruct intraday vendor publication times.

Warnings about first/last price dates may reflect coverage differences or different source publication times. The report does not automatically shorten histories or forward-fill prices. The count of securities with at least 253 observations is descriptive and does not establish continuous calendar coverage.

If the catalog is missing or its generation is stale, rebuild it using `shiny-alpha catalog "$SNAPSHOT_ID"`, then rerun the research check. There is no need to re-download or re-normalize an unchanged completed dataset for a catalog rebuild.

## Price labels that differ from metadata labels

Provider bulk tables can use different labels for the same security. The identity layer preserves the original normalized price labels and adds a lookup only when all these conditions hold:

1. An exact-symbol SF1/SF2 metadata row supplies the same permanent ID as an unambiguous SEP/stocks equity record under another label.
2. A source `tickerchangefrom` event explicitly links the equity metadata label to that price label.
3. The equity metadata's declared first/last price dates cover the entire observed price history.
4. The canonical label does not also have prices under that identity, and only one priced alias is accepted per identity.

Company-name similarity, a numerical suffix, or an SF2-only record is insufficient. Ambiguous IDs, incompatible lifetimes and mixed-label price histories remain unresolved rather than being guessed or silently merged.

`resolved_metadata_aliases` records accepted links. Coverage and delisting counts use unique permanent IDs to avoid double-counting aliases. Remaining orphan records stay errors. The same shared lookup is used by the momentum data reader, including routing source corporate actions and counterparties onto the actual price labels. Duplicate events after alias mapping cause an explicit error rather than a double cash credit.

These bounds checks validate identity consistency; they do not filter historical eligibility using a future delisting date. Applying this code fix does not rewrite raw/normalized datasets or require normalization again. Rerun `research-check` to create a new report for the existing normalized generation.

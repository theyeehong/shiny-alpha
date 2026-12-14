# System validation and research workflows

Run these commands from `code/` in your activated `venv-linux`. Existing market
data does not need to be downloaded or normalized again for this update.
The commands below are offline. For new acquisitions plus all checks, use
`shiny-alpha data-pipeline`; see [the full pipeline](data_pipeline.md).
It uses your local credentials only when a download is needed. The existing
individual commands remain available.

## Start with accounting validation

```bash
# Nine synthetic, hand-calculated controls; no market data or API key needed.
shiny-alpha engine-check

# Audit an existing completed experiment without rerunning it.
shiny-alpha reconcile "$SNAPSHOT_ID" --run latest
```

Controls cover flat and appreciating buy-and-hold, forward and reverse splits,
cash dividends with withholding, cash and mixed acquisitions, stock spinoffs,
and explicit fees/slippage. Each compares every simulated closing equity value
and final cash/shares with hand-calculated answers, then runs the independent
ledger replay. Results live under `data/experiments/engine_checks/`.

`reconcile` replays opening corporate actions, trades and closing dividends
from the CSV ledgers using Decimal arithmetic. Every session checks holdings,
cash, notional, fee-component sums, slippage, dividend cash and marked equity.
It rejects missing/duplicate holdings, unknown ledger events, negative cash or
shares, inconsistent fill cash and out-of-calendar ledger rows. New runs must
pass automatically before complete-period metrics are published. A failure
leaves partial diagnostics and a failed manifest, without a complete PDF or
automatic performance dashboard launch.

For old experiments, every invocation creates a new directory under
`<backtest-run>/accounting/<audit-id>/`. Primary manifests, metrics, ledgers and
existing PDF provenance remain unchanged. The audit contains input SHA-256
hashes, `accounting.json`, `accounting.md` and `daily_pnl.csv`.

The replay validates consistency of the recorded transactions. It cannot
establish that the provider supplied every action, correct merger terms or a
realizable historical price. Its monetary tolerance is USD 0.000001 plus
1e-12 relative; its share tolerance is 1e-9 plus 1e-12 relative. Cash and shares
are not rounded or repaired to make an audit pass. The engine remains strict
about unsupported held events and missing marks.

Daily P&L separates equity change, recorded fees, slippage, gross dividends and
withholding. `market_and_corporate_pnl` is the residual after those items; it
includes price changes and corporate stock distributions. `corporate_cash` is
informational within that residual and must not be added again. Turnover is
gross traded notional divided by previous equity, rather than half-turnover.
This decomposition does not reconstruct a counterfactual no-cost portfolio.

## Controlled transaction-cost comparisons

```bash
shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe sp500 --strategy momentum --allocation inverse_volatility \
  --name "S&P 500 baseline" --tag baseline --tag costs

shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe sp500 --strategy momentum --allocation inverse_volatility \
  --cost-scenario no_trading_costs \
  --name "S&P 500 without trading costs" --tag diagnostic --tag costs
```

The second scenario sets all trading fees and slippage to zero and reruns the
simulation. Dividend withholding remains configured. The manifest labels the
scenario and records the effective slippage setting. Fixed-share cash
constraints can produce different holdings between scenarios, so adding fees
back to a saved equity curve is not equivalent. Strategy, universe and
allocation remain required CLI arguments. `--no-pdf` is useful
for batch research.

## Configuration, provenance and profiling

`code/configs/runtime.toml` contains shared `[processing]` defaults for
`memory_limit` and `threads`. Precedence is:

1. Explicit CLI overrides, where available.
2. Explicit experiment settings for backtests and preflights.
3. Shared runtime settings, then the built-in 8GB/four-thread fallback.

The included runtime profile uses 8GB/eight threads. `read_db.py` uses the same shared defaults;
its explicit Python/CLI options override them. Changing thread count permits
DuckDB parallel workers; it does not parallelize the sequential portfolio loop.

```bash
shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe all --strategy momentum --allocation equal_weight \
  --memory-limit 8GB --threads 8
```

Configuration diagnostics flag insufficient investment capacity, caps that can
force equal weights, weekly rebalancing with monthly momentum anchors, and
high thread counts. They do not silently change strategy parameters.

New manifests include Python/OS information, installed relevant dependency
versions and an aggregate source hash over `src/**/*.py` plus `pyproject.toml`.
Git commit is recorded when the repository root matches this project. Source
hashes also capture uncommitted source changes. Configurations, input manifests
and fee profiles retain their existing separate hashes. Credentials, `.env`
contents, environment variable values and package-source URLs are not recorded.
A source hash change during a run stops publication.

`profile.json` records stage timings and elapsed processing time. If `psutil`
is installed (the dashboard extra includes it), process RSS is sampled every
100ms. This includes pre-existing process memory and can miss brief peaks; it
is not a hard peak-memory guarantee. Without psutil, memory is null and timings
still work. Backtest profiling covers input validation, market preparation,
data preflight, simulation and accounting; PDF generation and UI launch happen
after the manifest is finalized and are outside that profile.

For equity backtests, `profile.json` also lists `simulation_breakdown.steps`
from slowest to fastest. Each entry has the elapsed seconds and number of
calls for action lookup and processing, price lookup and adjustment checks,
signal selection, allocation, trade planning, execution, valuation or ledger
writing. Nested work is counted once. For example, the time spent writing a
ledger row during trade planning is assigned to ledger writing. The remaining
loop work and instrumentation time are included in `unattributed_seconds`.
If the simulation stops early, the breakdown covers the work done up to the
failure.

Equity simulations load raw corporate actions by calendar year and retain at
most two years in memory. Each lookup still uses the requested ticker and
date window before applying the existing reviews and settlement rules.
Monthly stock-bar queries read only the relevant year when the normalized
Parquet data has year partitions.

Failures retain `diagnostic.json` with category, failed stage and next steps.
Recognized ticker/date errors include read-only SQL for inspecting source
prices and actions. A failed portfolio simulation is not resumable mid-run;
start a new experiment after correcting the underlying issue.

## Data preflight

```bash
shiny-alpha preflight "$SNAPSHOT_ID" \
  --universe sp500 --strategy momentum --allocation inverse_volatility
```

This also runs automatically before each new backtest and writes
`preflight.json`. It reports internal gaps relative to the benchmark calendar,
unchanged zero-volume runs, invalid price/volume rows, source action inventory,
and price-factor changes outside source precision without a matching split
row. It also flags source action types the event dispatcher does not recognize,
before a future holding might encounter one. Reviewed split overlays and
unresolved terminal outcomes are listed separately; see [action reviews](action_reviews.md). Recognized
types can still require consideration or combination-specific review. Reports
show counts and bounded examples across the requested interval.
These are coverage candidates across all stocks, including unselected stocks;
a gap may be a halt rather than missing data. No fills, exclusions or missing
actions are invented. The existing held-security checks remain decisive.
Benchmark observations still do not independently certify exchange holidays.

## Experiment library

```bash
shiny-alpha experiments list --snapshot "$SNAPSHOT_ID"
shiny-alpha experiments list --tag costs

shiny-alpha experiments annotate "$SNAPSHOT_ID" --run latest \
  --name "Baseline review" --tag baseline --note "Inspect turnover and cash exposure"

shiny-alpha experiments compare "$SNAPSHOT_ID" RUN_ID_1 RUN_ID_2
```

Names, tags and notes live in atomic `annotations.json` sidecars and can be
changed without invalidating original PDF hashes. Supplying tags replaces the
tag list; an annotation name must be nonempty. Compare output lists every
different configuration field and the recorded code/input/fee hashes, alongside
reconciled full-run results. Missing legacy provenance is unknown, not assumed
equal. The Streamlit dashboard displays names and allows annotation editing,
configuration comparisons, daily accounting replay/P&L download, and inspection
of warnings, timings and memory measurements.

## Process and publish a new downloaded snapshot

```bash
# After downloading the new snapshot yourself:
shiny-alpha process "$NEW_SNAPSHOT_ID"

# Resume the same processing journal after a failure/interruption:
shiny-alpha process "$NEW_SNAPSHOT_ID" --resume PIPELINE_RUN_ID

# Validate a candidate without changing the published-data pointer:
shiny-alpha process "$NEW_SNAPSHOT_ID" --no-publish
```

The command records stages under `data/experiments/pipelines/`: source archive
hashes -> audit -> normalization/reuse -> catalog -> research checks -> local
publication. Resume verifies source archive hashes again, can reuse its passing
audit and a completed matching normalization, and checks normalized files before
research checks. It does not resume partially written Parquet generations. It
preserves old raw/normalized generations and experiments.

After passing checks, an atomic `data/catalog/current.json` pointer identifies
the usable generation. Explicit backtest snapshot selection is unchanged.
Concurrent processing of the same snapshot is locked; publication is also
locked. A failed validation does not replace the pointer. Schema removals,
type changes or unit changes versus the published generation block publication
and retain a candidate comparison report. Review those changes before adopting
them. The pointer does not claim that historical vendor revisions were absent.

```bash
# Cheap schema and registered row-count comparison:
shiny-alpha snapshot-diff "$OLD_SNAPSHOT_ID" "$NEW_SNAPSHOT_ID"

# Exact source-value comparison by natural key, excluding normalization metadata:
shiny-alpha snapshot-diff "$OLD_SNAPSHOT_ID" "$NEW_SNAPSHOT_ID" \
  --table stocks --table fundamentals
```

Exact comparisons can be expensive. They count added, removed and changed
common-key rows, including null-valued keys, using all shared source columns.
Schema differences are reported separately; added/removed fields are not
pretended to have been compared. No row-hash approximation is used. New snapshot
downloads still use the provider's available bulk archives; this feature does
not claim an incremental provider download API or automatically schedule jobs.

## SQL editors

```bash
shiny-alpha catalog-sql "$SNAPSHOT_ID"
shiny-alpha catalog-sql "$SNAPSHOT_ID" --platform windows
```

Run the generated SQL in the DBeaver connection where you will query data.
It registers every normalized table as a TEMP Parquet view, preserving source
data and persistent catalog views. Re-run it after reconnecting, or configure
connection initialization SQL. `native` matches the command's operating system;
`windows` translates a Windows-mounted WSL project root into a Windows drive
path. A Windows path is not guessed for a Linux-only filesystem. Paths with
spaces are SQL-quoted. Output defaults to `data/cache/sql/`.

## Manual deployment preparation

### Freeze a completed strategy

Give a reconciled backtest a version name and paste the run folder printed at
completion. Keep the path in quotes. A Windows path, WSL native path, or
clickable local file URI works.

```bash
shiny-alpha frozen-strategy freeze momentum-v1 "$RUN_FOLDER"
shiny-alpha frozen-strategy extend momentum-v1 "$NEW_SNAPSHOT_ID" --end 2026-12-31
shiny-alpha frozen-strategy plan momentum-v1 "$NEW_SNAPSHOT_ID" --asof 2026-12-31
```

The version keeps the selected strategy's signal settings and the run's shared
settings, including the allocator, sizing, macro and cash policies, fee
settings and overrides. For example, a momentum freeze saves its lookback and
skip settings. RSI and Bollinger settings appear only in their respective
strategies' freezes. Existing frozen versions remain usable. To create a
version with the smaller configuration or to change settings, freeze a
completed run under a new name. Each version records which run and code
generated the baseline. Extensions replay from the original start using the
specified checked snapshot and save a separate backtest linked to the frozen
version. Data revisions can change the earlier portion of a replay. Each
extension records the data and installed engine it used. Use `--fred-snapshot` to pin
the ALFRED archive or use the published one by default.

For monthly compound momentum and composite momentum, `plan` calculates one
month-end signal without replaying trades. It outputs the ranked picks and
target equity weights, including the cash allocation. Look for `plan.md`,
`plan.json`, and `picks.csv` under
`data/deployment/frozen_strategies/<name>/plans/`.

Supply `--equity` for a preview from a USD portfolio amount:

```bash
shiny-alpha frozen-strategy plan momentum-v1 "$NEW_SNAPSHOT_ID" \
  --asof 2026-12-31 --equity 5000
```

Each row shows its target budget, whole shares rounded down at the decision
close, and estimated position value. The cash row shows the target cash and the
estimated balance after rounding, before fees and slippage.

Supply account cash,
holdings and quotes together to draft whole-share buys and existing-position
sells, with estimated fees and remaining cash:

```bash
shiny-alpha frozen-strategy plan momentum-v1 "$NEW_SNAPSHOT_ID" \
  --asof 2026-12-31 --holdings holdings.csv --quotes quotes.csv --cash 5000
```

Use holdings belonging to that strategy and quotes for each selected and held
symbol. Their CSV dates must match the month-end decision date. Positions
omitted by the model are drafted for sale. The draft estimates sale proceeds
before ranking buys, includes slippage and fees, and scales purchases to
respect the cash reserve. Review `orders.csv` and submit manually in Moomoo.

### Draft orders from explicit targets

Supply small, normalized CSVs with exact stored tickers and one shared date:

```csv
# holdings.csv (remove this comment line from the actual file)
date,ticker,quantity
2026-11-20,AAPL,5
```

```csv
# targets.csv
date,ticker,target_quantity
2026-11-20,AAPL,7
```

```csv
# quotes.csv
date,ticker,price
2026-11-20,AAPL,100
```

The example price is fictional and is not a current quote. Use your own
verified USD price and account data. A zero-position account uses a holdings
file containing only the header.

```bash
shiny-alpha prepare-orders \
  --holdings holdings.csv --targets targets.csv --quotes quotes.csv \
  --cash 5000 --asof 2026-11-20

shiny-alpha reconcile-positions \
  --expected expected_holdings.csv --actual broker_holdings.csv \
  --expected-cash 500 --actual-cash 500 --asof 2026-11-20
```

Order drafts use [momentum.toml](../configs/experiments/momentum.toml) by default.
Pass `--experiment` to select a different profile. Drafts live under `data/deployment/proposals/`. They require same-date
inputs, quotes for all held/targeted securities, valid quantities, configured
position caps for increases and estimated cash/reserve feasibility. Untargeted
existing positions stay unchanged; exits require explicit zero targets. Sells
are estimated before buys. Whole-share buys are rounded down; fractional sales
are flagged for broker review. Blocked orders retain a reason. Identical inputs
reuse a proposal ID, reducing accidental duplicate draft creation. No orders are
sent, and the CSV is not a broker import contract. Actual prices, fees and
settlement eligibility must be checked before manual execution.

Position reconciliation reports quantity differences (1e-9 share tolerance) and
cash differences (USD 0.01 tolerance) under `data/deployment/reconciliations/`.
It changes no balances and fetches no broker data. Historical backtest targets
must be deliberately converted to a same-date reviewed input; old experiment
files are not accepted as current live instructions.

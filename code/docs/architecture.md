# Architecture

## Independent components

```text
src/shiny_alpha/
|-- core/          configuration, paths, locks, provenance and profiling
|-- data/          provider adapters, normalization, validation and storage
|-- universe/      historical eligibility and configurable security filters
|-- signals/       momentum and future signal calculations
|-- portfolio/     selection, risk estimation, allocation and share sizing
|-- strategies/    component composition and rebalance policies
|-- execution/     order models, simulated fills, fees and manual exports
|-- backtest/      historical simulation, cash/position accounting and results
|-- research/      readiness/preflight checks, accounting controls, comparisons and metrics
|-- dashboard/     interactive exploration of saved experiments
|-- reporting/     saved-run analysis, Markdown summaries and PDF exports
`-- interfaces/    command line and local dashboard
```

Signal generation and portfolio construction are separate interfaces. Momentum is the implemented strategy; equal-weight and inverse-volatility allocation share the simulation engine. Future risk-parity, minimum-variance and mean-variance implementations can use the same allocation interface. Replacing an allocation method must not require rewriting data access, signals, execution or reporting.

The allocation context exposes a past-only return window. Expected-return/covariance estimators and optimization objectives remain future implementations. Historical S&P 500 membership and broad eligible equities are independent universe selectors. Backtest CLI calls explicitly select universe, strategy and allocation.

Offline manual-order drafts and account snapshot reconciliation currently live in `execution/manual.py`; a persistent live account ledger, fill importer, live signals and broker adapter are not implemented. The dashboard reads saved experiments. See [system workflows](system_workflows.md) for processing/publication, independent accounting replay, provenance, profiling and SQL-editor setup.

## Data directories

| Directory | Purpose |
| --- | --- |
| `data/raw/` | Original provider downloads, separated by provider and retrieval version |
| `data/normalized/` | Standardized Parquet datasets retaining source identity |
| `data/catalog/` | DuckDB catalog and dataset registrations |
| `data/cache/` | Rebuildable intermediate computations |
| `data/experiments/` | Run configurations, data references, metrics, holdings and trades |
| `data/deployment/` | Offline manual-order proposals and position/cash reconciliation reports |

All generated contents are ignored by Git. Git exclusion is not a backup: raw snapshots and actual portfolio records should be included in the user's chosen backup process.

## Research boundaries and remaining limits

- Retain download provenance, data versions and reproducible experiment configurations.
- Evaluate universe membership historically and account for ticker changes, corporate actions and delisting outcomes.
- The fundamentals as-of helper uses a conservative filing-date cutoff; intraday availability and complete historical vendor vintages are not reconstructed.
- Instrument classifications come from the supplied snapshot; complete historical category reconstruction remains unfinished.
- Keep Sharadar and future Yahoo observations distinguishable; yfinance ingestion and cross-provider reconciliation remain unfinished.
- Frozen monthly momentum versions can generate month-end stock targets and offline manual-order drafts from same-date CSV inputs. Actual-fill importing remains future work.
- Separate target weights from affordable share quantities, fees, cash constraints and simulated execution.
- Manual exports create order proposals only; they do not submit live orders.

## Configurable baseline, subject to research

- Prior 12-month momentum excluding the latest month.
- Monthly or weekly rebalancing.
- Configurable holding count and allocation; whole-share buys and unused cash.
- Initial research filters: price at least USD 5 and trailing 20-session average dollar volume at least USD 5 million.
- Signals calculated after close; simulated orders execute in a subsequent session.
- SPY total-return comparison, Moomoo Malaysia fees and slippage sensitivity.
- Chronological development, validation and untouched test periods remain a research workflow to apply; they are not automatically inferred by the backtest runner.

These settings are configurable starting hypotheses, not assumed profitable rules or permanent platform restrictions.

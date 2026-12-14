# Universe, strategy and allocation selectors

These are independent choices:

All three flags are required on every `backtest` invocation. No universe,
strategy or allocation is selected implicitly, including when `--experiment`
points to a TOML containing those settings.

```bash
shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe all \
  --strategy momentum \
  --allocation inverse_volatility

shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe sp500 \
  --strategy momentum \
  --allocation inverse_volatility
```

Check the available flags and tests from `code/` with the venv active:

```bash
python -m unittest discover -s tests -v
shiny-alpha backtest --help
```

S&P 500 membership uses the normalized `sp500` table.

| Selector | Implemented values | Purpose |
| --- | --- | --- |
| `--universe` | `all`, `sp500`, `funds` | Securities eligible for new selections at the decision close |
| `--strategy` | `momentum`, `composite_momentum`, `reversal`, `rsi`, `bollinger`, `overnight`, `overnight_down_day` | Signal and execution model |
| `--allocation` | `equal_weight`, `inverse_volatility` | Weights of selected candidates |

`all` preserves the previous behavior. It does not buy every symbol: instrument
category, minimum raw price, liquidity, complete signal history and risk-window
requirements still apply. Current delisted status is not an exclusion. `sp500`
adds historical membership before top-N selection and allocation.

The equity engine supports `momentum`, `composite_momentum`, `reversal`, `rsi` and `bollinger`
with the `all` and `sp500` universes. The two overnight
strategies, `overnight` and `overnight_down_day`, use the explicit `funds`
universe. See [strategy documentation](strategies/README.md) for entry rules
and commands.

## Historical membership

At each decision close the selector requires the most recent completed calendar
quarter's `historical` snapshot, then replays `added`/`removed` effective events
strictly after the snapshot and through the decision date. Events on the snapshot
date are already reflected in the complete snapshot and are not replayed.

Current refresh lists and future snapshots never seed past membership. Missing
quarters, duplicate/conflicting events, unknown actions or unresolved identities
stop the run. Members resolve through the shared permanent-ID map, including
verified price-label aliases. Member counts need not equal exactly 500 because
of share classes and source timing. All 312 baseline decision dates were checked
against the local snapshot.

The source's complete historical snapshots begin on 1998-03-31. Earlier decisions
require an earlier complete seed and are unsupported by this implementation.
Source dates do not distinguish market open from close; the model includes
effective changes at that date's decision close. Publication timestamps and
original data vintages are not reconstructed. Member labels use the current
Sharadar identifiers in the supplied snapshot, as the provider documents.

Membership filters candidates at scheduled decisions, not continuously between
rebalances. An index removal is acted upon at the next decision; an execution-day
change is not anticipated by the previous close's plan. Existing holdings and
corporate-action receipts retain full accounting outside the selected universe.
New members can use their available pre-membership price history for signals.

## Settings and audit trail

The same selectors can be stored under `[backtest]` in the experiment TOML:

```toml
universe = "sp500"
strategy = "momentum"
allocation = "inverse_volatility"
```

The three mandatory CLI selections override the corresponding TOML values.
Other experiment settings are loaded as before; existing runs stay readable.
Names are saved in the manifest and
shown in Markdown/PDF reports. `decisions.csv` records universe size and its
historical snapshot reference date. `eligible_count` is after membership and
the strategy's other filters. Raw membership size/reference are blank for `all`.
S&P 500 runs verify the extra membership dataset; strategy-specific required
tables are added to integrity checks and `input_tables` in the manifest.

## Adding strategies

Implement a class under `signals/` with `candidates(market, asof)` returning
ranked `Candidate` objects using only data available by `asof`. Register its
factory as a `StrategyDefinition` in `strategies/registry.py`, including any
extra input tables and assumptions. The CLI derives choices from that registry;
the engine and argument handling need no strategy-specific branch. Add tests
for future-data independence. Fundamental signals need explicit filing-date,
availability-date and revision handling.

Universe providers have their own registry in `universe/selection.py`. Allocation,
rebalance schedule, fees, fills, corporate actions, accounting and reporting remain
shared. The current strategy interface supplies candidate rankings; specialized
future exit/scheduling rules may need additional interfaces.

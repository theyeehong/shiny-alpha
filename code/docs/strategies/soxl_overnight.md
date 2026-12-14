# SOXL close-to-next-open research strategy

For entries restricted to sessions with a negative open-to-close return, see
[SOXL down-day overnight](soxl_overnight_down_day.md).

## Compound and fixed-notional sizing together

The overnight CLI now runs both sizing policies by default:

```bash
shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe funds --strategy overnight --allocation equal_weight
```

Both use the same dates, signals, corporate-action policy and cost scenario.
The compound run starts with the configured `initial_capital` and reinvests account cash.
The fixed-notional run uses the configured `daily_budget` as its **fee-inclusive entry budget** every close:
maximum affordable whole shares, spare change left as cash, no profit reinvestment.
A share price above the budget results in a rejected entry, never fractional shares.
The last in-period session only sells; it does not open an unpaired overnight.

Before each new close, bookkeeping transfers restore the trading cash sleeve to
the configured budget. Gains move into outside cash and losses are topped up from outside
cash, with no funding limit. Residual cash is part of the next budget, not an
extra investment. A mandatory exit-fee shortfall can receive a separate top-up.
These are hypothetical research cash transfers, not broker withdrawal instructions.
`funding.csv` records their date, phase, amount and cash balance. Independent
accounting replays these transfers as well as every fill and corporate action.

Fixed-mode P&L = ending cash + cumulative withdrawals - cumulative deposits -
initial funding. Deposits/withdrawals never count as trading profits. Entry fees
are included in the entry budget; exit fees and dividend withholding remain
active. There is no fixed-mode account CAGR or compounded return.

Two independent experiment folders are saved, linked by `sizing_comparison.json`
with pinned input hashes. Either dashboard selection shows both methods:
cumulative net P&L, P&L drawdown in dollars, monthly and annual P&L, costs, funding
and original ledgers. The compound account also keeps its equity and return
charts. The capital-independent price-return calendar remains a shared reference.
Automatic PDFs include both sizing policies. Dollar P&L is not a capital-efficiency
ranking because the two policies use different amounts of capital.

Monthly/yearly P&L adds booked daily amounts: entry costs on the close, exits on
the next open, and dividends on modeled ex-date close. It is not an exit-month
round-trip attribution. The separate price-only reference compounds by exit month.

Optional overrides:

```bash
# Run only one method.
shiny-alpha backtest "$SNAPSHOT_ID" --universe funds --strategy overnight \
  --allocation equal_weight --sizing compound
shiny-alpha backtest "$SNAPSHOT_ID" --universe funds --strategy overnight \
  --allocation equal_weight --sizing fixed_notional
# Change the fixed entry budget while still running both.
shiny-alpha backtest "$SNAPSHOT_ID" --universe funds --strategy overnight \
  --allocation equal_weight --daily-budget 1000
```

This close-to-open model uses `daily_budget`. RSI and Bollinger use a budget
for each new stock position. See [indicator sizing](indicator_strategies.md#fixed-notional-entries).
Python `run_backtest` runs one explicit config. `run_sizing_backtests`
orchestrates paired runs.

## Overnight execution rules

```bash
shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe funds --strategy overnight --allocation equal_weight
```

The registered default experiment is `configs/experiments/soxl_overnight.toml`.
The universe, strategy and allocation remain required CLI choices. Explicit
`--experiment`, `--start`, `--end`, resource options and cost scenarios still
work. Run from `code/` in the activated environment.

## Agreed baseline

- Start with the configured initial capital and compound available cash; whole-share buys, no borrowing.
- Buy SOXL at each regular-session close, sell all shares at the next session
  open, including Friday-to-Monday and holiday gaps. Morning sale proceeds are
  available for the next afternoon's purchase; cash settlement is not modeled.
- Size the maximum affordable whole-share order using that final closing
  price, modeled slippage and the configured fee quote. This is explicitly
  **idealized closing-price sizing**, not a causal pre-close MOC order model.
- The provided cost scenario uses the existing Moomoo Malaysia TOML profile
  and 10 basis points of slippage on each fill. These are scenario assumptions;
  original historical fee schedules and actual broker executions are not rebuilt.
- Sell the last overnight holding on the final in-period session's open and
  do not buy at its close. Ending holdings are flat, including final sale fees.
- If the allocation cannot buy one share plus fees, log a rejected entry and
  keep the cash. This means the strategy attempts each eligible close but cannot
  guarantee a filled order after capital becomes insufficient.

The sample spans 2010-03-11 through 2026-11-16, the SOXL history in the current
snapshot. Change the dates for another snapshot or research interval. SPY is
the default benchmark and independent session calendar; its gross adjusted
return is anchored at the **first simulated close**. Set `benchmark="SOXL"`
for a direct fund buy-and-hold comparison, noting that this uses the fund's own
observations as the calendar and cannot independently detect its missing dates.

## Prices and corporate actions

ETF prices come from `funds`; permanent identities come from SFP ticker records.
The adapter never substitutes the equity `stocks` table. The explicit basket
does not use the momentum strategy's price, liquidity, category or lookback
filters. The eight unrelated stock factor conflicts do not become ETF fixes or
automatic ETF exclusions.

Fills and marks use raw prices. A raw open is reconstructed from the source
split-adjusted open multiplied by raw close / split-adjusted close. Daily source
rounding, especially at small back-adjusted prices, introduces uncertainty;
these are not validated intraday auction executions or capacity estimates.
Source split and distribution guards remain active for held overnight gaps.

Splits adjust entering shares before the opening sale. Cash-dividend entitlement
belongs to entering overnight holders even when sold that morning. An ex-date
closing purchase creates no entitlement to that dividend. The existing dividend
policy credits net cash at ex-date close **after** the closing buy, retaining
the configured withholding (30% in the template). That cash is available from
the following session. Actual payment dates, distribution-specific tax treatment
and broker account restrictions are not reconstructed.

Missing held marks/opens, unexplained adjustments, unknown actions and mandatory
exit fees exceeding available cash stop the run. Missing source events are not
silently ignored. Scoped fund preflight checks every required basket/benchmark
session, while held-event validation runs during the simulation.

## Reuse and reporting

The strategy is named `overnight`, rather than hardcoding SOXL in the execution
loop. Change `tickers` in a copied experiment to research SOXX or another explicit
ETF basket; set `holdings` high enough to cover it and choose allocation/caps.
`rebalance="daily"` is required for this schedule. Equal weight needs no momentum
warmup. Inverse volatility uses a complete prior-session risk window; start
later if the instrument lacks enough earlier observations. For one fund and a
100% cap, both allocators produce the same target weight.

The shared fill/fee code serves both existing next-open strategies and this
close/open schedule. Order ledgers distinguish execution and decision sessions,
generic reference prices and the idealized sizing assumption. Closing fills
do not masquerade as opening fills. Independent accounting verifies chronological
open/close cash flows and ex-date entitlements. Legacy ledgers remain readable.

The normal backtest command writes the performance, trade and timing PDFs. Open Streamlit manually with
`shiny-alpha dashboard` to view saved experiments. Use `--no-pdf` to skip
PDF generation for a batch run.

```bash
# Separate diagnostic path: zero trading fees and slippage; withholding retained.
shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe funds --strategy overnight --allocation equal_weight \
  --cost-scenario no_trading_costs --name "SOXL overnight without trading costs"

# ETF-specific preflight:
shiny-alpha preflight "$SNAPSHOT_ID" \
  --universe funds --strategy overnight --allocation equal_weight
```

All results remain simulations under these assumptions, including the explicit
idealized close sizing, price reconstruction and constant cost scenario.

## Capital-independent calendar returns

The dashboard Calendar returns tab adds a second monthly heatmap below the
funded portfolio charts. It compounds split-adjusted next-open/previous-close
price ratios for every scheduled overnight. It ignores account balance,
quantity, rejected fills, fees, slippage, cash reserves and all distributions
(including dividends). Positive desired basket weights are normalized to 100%.
This is price-only exposure, not total return or a zero-fee funded-account replay.
An overnight is attributed to its exit date, so a December close to January open
belongs to January. Missing source prices are errors; absent calendar months
remain n/a. Colour caps do not cap the hover values.

New backtests build `price_returns.csv` and `price_returns.json` automatically.
Opening an older completed overnight run in the dashboard builds these sidecars
from its saved targets, session calendar and pinned local normalized fund data.
The first build verifies source fund-file hashes; cached views need no database
query. Primary manifests, metrics and trade ledgers remain unchanged. Source
fund files must still exist for an uncached older run. Nothing is downloaded.

```bash
# Explicitly backfill an existing completed experiment without rerunning trades:
shiny-alpha price-returns "$SNAPSHOT_ID" --run latest

# Regenerate its PDF to include the new calendar section:
shiny-alpha report "$SNAPSHOT_ID" --run latest
```

The PDF places the additional calendar on the following page for readability.
Sidecars record input hashes and detect stale/tampered files; use
`price-returns --force` only after reviewing changed inputs. Other execution
models retain their existing calendar views. Their capital-independent return
calculations require a strategy-appropriate model, rather than adding fees back
to an equity curve.

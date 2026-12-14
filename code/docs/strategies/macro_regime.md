# Macro regime sector filter

The filter is a separate option for `momentum`, `composite_momentum`, `reversal`,
`rsi`, `bollinger`, and `value`, with `all` or `sp500`. The strategy still defines
ranking and normal exits. The filter determines eligible sectors.

First publish the [FRED/ALFRED data](../fred_pipeline.md) with
`shiny-alpha fred-pipeline`. The following loop compares all four modes using
the same dates, stock strategy, sizing, and costs.

```bash
for mode in off observed ridge arima; do
  shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 \
    --strategy composite_momentum --allocation equal_weight \
    --macro-regime "$mode" --sizing compound --name "Composite momentum: $mode"
done
```

The enabled modes use the current local FRED snapshot by default. Add
`--fred-snapshot ID` to pin a particular vintage
archive. There are no API calls during a backtest.

- **Off:** The selected strategy and universe run unchanged.
- **Observed:** Compare the latest available monthly fed funds rate and
  year-over-year headline CPI with their own historical cutoffs.
- **Ridge:** Fit separate direct models for the fed funds rate and headline CPI.
  Use the latest shared feature month with both levels and three-month changes.
  Forecast the month three months after the rebalance month. For example, a
  January decision targets April. If December is the latest complete feature
  month, the training labels are four months after their feature dates.
- **ARIMA** fits each series from its own monthly history. The tuned defaults
  are ARIMA(1,1,1) on 120 months for fed funds and ARIMA(1,0,0) on 240 months for
  year-over-year headline CPI. Each series uses its own latest release month
  and forecasts to the same target month, three months after the decision
  month by default.

Refresh the regime at the last benchmark session each month. Use only values
whose ALFRED vintage was valid on the previous calendar day. Ridge fits all
available training pairs with published outcomes as of the cutoff. It
standardizes the predictors on those rows and applies the Ridge penalty to the
slopes. ARIMA fits up to each series' configured number of calendar months
and requires at least 60 published observations per series. Missing months
keep their calendar positions during fitting.

Each threshold uses the mode's configured percentile over the calendar window
before that series' latest usable reading. Up to two missing readings per window are
skipped. Other coverage failures stop the run. Both values must be **strictly
above** their respective cutoffs, even if they are falling. In that case the
candidate universe is restricted to Consumer Defensive (Staples), Healthcare
and Utilities. Otherwise all sectors in the selected universe remain eligible.
Daily entry/exit strategies apply the new filter at month end and submit sells
for held stocks outside those sectors. Scheduled ranking strategies apply it at
their next scheduled decision. Orders use the normal next-open fill rules.

No separate growth screen or recession model is applied. Sector labels come
from the Sharadar snapshot and may differ from classifications that were in use
historically. Missing or conflicting labels are excluded in defensive regimes.

### Configure cutoffs by mode

Edit `macro_percentile` under `[macro]` in the profile for the mode you run.
For example, set it to `0.65` to test the 65th percentile.

| CLI mode | Settings file |
| --- | --- |
| `--macro-regime ridge` | [ridge.toml](../../configs/macro/ridge.toml) |
| `--macro-regime observed` | [observed.toml](../../configs/macro/observed.toml) |
| `--macro-regime arima` | [arima.toml](../../configs/macro/arima.toml) |

The shipped ARIMA profile uses the 65th percentile with a 120-month cutoff
window. Edit the fed funds and inflation orders and training windows
independently in that file. Supported orders are `[1, 0, 0]`, `[1, 1, 0]`,
`[0, 1, 1]`, and `[1, 1, 1]`. The first uses an estimated mean. The
differenced models use zero drift. The training windows set how much history
each forecast can use. The cutoff window sets how much history each percentile
uses. The selected profile applies across stock strategies. Explicit macro
settings under `[backtest]` take precedence over the mode profile.

### Yield-curve cash sizing

Use [yield_curve_cash.toml](../../configs/macro/yield_curve_cash.toml) to edit the
recession probability cutoffs and cash targets. The 15% and 30% probability
cutoffs map to cash targets of 2%, 15%, and 30%. An exact cutoff enters the
higher band. The cash rule works with monthly momentum and composite momentum
using compound sizing. The sector filter is optional and takes its own settings.

```bash
shiny-alpha fred-pipeline --keep-snapshots
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy composite_momentum \
  --allocation equal_weight --sizing compound --cash-policy yield_curve
```

The policy uses the last benchmark session of each month and the latest paired
`GS10` and `GS3M` monthly observations published by the preceding calendar day.
The curve must have a paired observation within the preceding two months.
Subtract the 3-month yield from the 10-year yield in percentage points and
apply the published fixed probit, `Phi(-0.6045 - 0.7374 * spread)`. The target
recession month is 12 months after the observation month.
[Published probit](https://www.newyorkfed.org/medialibrary/media/research/current_issues/ci12-5.pdf#page=3)
uses a secondary-market bill yield. This policy substitutes the 3-month
constant-maturity yield available through ALFRED. Results before the 2006
paper are a retrospective application of the published calibration.

The engine resizes equity positions at the next regular open using a budget
derived from the prior close. Actual cash can differ from the target because
of trading costs, share rounding, price moves and allocation limits. Cash
earns no interest in the simulation. The trade PDF shows the recession
probability, risk band, target month, spread and cash target on the buy and sell
decisions. The allocations pages show realized closing cash.

`decisions.csv` records the regime, cutoff date, input months, thresholds,
forecast or observed values, and cash policy decisions. `manifest.json` records
the effective settings, FRED snapshot and hashes.

### Credit-spread percentile cash overlay

Refresh FRED/ALFRED with `shiny-alpha fred-pipeline --include-credit-spread`.
The credit policy pairs monthly `BAA` and `GS10` values from the ALFRED
vintage available through the day before each rebalance. The separately
archived yields allow testing earlier dates than the published vintage history
of the precomputed `BAA10YM` spread.

```bash
# Use the same Sharadar and FRED snapshots for both comparisons.
for cash_policy in yield_curve yield_curve_credit; do
  shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy momentum \
    --allocation equal_weight --macro-regime ridge --sizing compound \
    --cash-policy "$cash_policy" --fred-snapshot "$FRED_SNAPSHOT_ID"
done
```

[credit_spread_cash.toml](../../configs/macro/credit_spread_cash.toml) sets the
reference window to 120 consecutive monthly spreads, ending one month before
the latest paired spread. The default 80th and 95th percentiles map to 2%, 15%,
and 30% cash. The engine uses the higher of the credit and yield-curve targets.
If the credit data are stale or a prior month is missing, the yield-curve target
applies and the decision records the coverage issue. Check the coverage count
in `report.md` and the credit spread, cutoffs, and both targets in
`decisions.csv` and the trade PDF.

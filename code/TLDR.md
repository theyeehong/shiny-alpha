SNAPSHOT_ID="20261203T121623Z_247d655b"

shiny-alpha data-pipeline

shiny-alpha fred-pipeline

shiny-alpha backtest "$SNAPSHOT_ID" \
	--universe sp500 \
	--strategy momentum \
	--allocation equal_weight \
	--macro-regime ridge \
	--sizing compound \
	--cash-policy yield_curve

shiny-alpha frozen-strategy freeze momentum-v1 \
  'C:\Users\yh\Documents\shiny alpha v3\data\experiments\backtests\20261203T121623Z_247d655b\20261205T062530Z_b8acb52e'

shiny-alpha frozen-strategy plan momentum-v1 \
  "$SNAPSHOT_ID" --asof 2026-11-30


# Quarterly earnings yield
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy value \
  --allocation equal_weight --macro-regime ridge

# universe
all
sp500
funds

# strategy
momentum
composite_momentum
overnight
overnight_down_day
reversal
value
rsi
bollinger

# allocation
equal_weight
inverse_volatility
minimum_variance

Minimum variance reweights the same picks in scheduled stock rebalances.
Use compound sizing and set `covariance_sessions = 126` and
`covariance_shrinkage = 0.25` in the experiment TOML to override these defaults.
The allocator uses aligned one-session total returns available at the decision
close. It blends sample covariance with a scaled identity, then minimizes
estimated portfolio variance with long-only weights and the configured cap.
Incomplete or flat history falls back to equal weights on the same picks.
See `allocation_status` in `decisions.csv` and weights in `targets.csv`.

# selection

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy momentum \
  --selection low_variance --allocation equal_weight --macro-regime ridge
```

Use `--selection rank` to pick by strategy score. With `low_variance`, the
selector compares every subset of the configured size within the top 20
eligible strategy ranks. It scores each subset at equal weights using the same
126-session lookback, with the off-diagonal covariances shrunk by 25% by default.
Then the requested allocator sets the final weights. Change `selection_pool_size`
in the experiment TOML to change the top-20 cutoff.
Original ranks are in `targets.csv` under `signal_rank`. See
`selection_status` in `decisions.csv` for incomplete-history fallbacks.

# macro-regime
off
observed
ridge
arima

# sizing
compound
fixed_notional
both
 
# cash policy
off
yield_curve
yield_curve_credit

# Configs

- Momentum: [momentum.toml](configs/experiments/momentum.toml)
- Composite momentum: [composite_momentum.toml](configs/experiments/composite_momentum.toml)
- Value: [value.toml](configs/experiments/value.toml) and [strategy notes](docs/strategies/value.md)
- Ridge percentile: [ridge.toml](configs/macro/ridge.toml)
- Observed percentile: [observed.toml](configs/macro/observed.toml)
- ARIMA forecast settings in [arima.toml](configs/macro/arima.toml)
- Yield-curve cash targets: [yield_curve_cash.toml](configs/macro/yield_curve_cash.toml), enabled with `--cash-policy yield_curve --sizing compound`
- Credit-spread cash overlay: [credit_spread_cash.toml](configs/macro/credit_spread_cash.toml). Refresh with `shiny-alpha fred-pipeline --include-credit-spread`, then use `--cash-policy yield_curve_credit --sizing compound`.

## Trade report

The trade PDF shows one portfolio snapshot per month. The closing date is
paired with that month's net portfolio return. Fixed-notional runs show
their usual monthly P&L measure. Equity, cash, annualized realized volatility,
inflation YoY and the Fed funds rate appear above the monthly positions. The macro values are the saved decision in force on the
first recorded session of that month. Ridge and ARIMA values are forecasts.
Each ticker has one row with its closing shares, weight and market value,
alongside entry fills, split share changes and net exit returns after fees.
Fully exited tickers remain visible in their exit month. Fixed-notional volatility adjusts daily returns for
external funding.

## Frozen strategy

```bash
# Set RUN_FOLDER to the exact folder link printed by a completed backtest.
shiny-alpha frozen-strategy freeze momentum-v1 "$RUN_FOLDER"
shiny-alpha frozen-strategy extend momentum-v1 "$NEW_SNAPSHOT_ID" --end 2026-12-31
shiny-alpha frozen-strategy plan momentum-v1 "$NEW_SNAPSHOT_ID" --asof 2026-12-31
```

For an account-sized draft, add `--holdings holdings.csv --quotes quotes.csv --cash 5000`
to the plan command. See [manual deployment](docs/system_workflows.md#manual-deployment-preparation).

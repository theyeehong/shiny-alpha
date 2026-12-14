SNAPSHOT_ID="20261203T121623Z_247d655b"

shiny-alpha data-pipeline

shiny-alpha fred-pipeline

shiny-alpha backtest "$SNAPSHOT_ID" \
	--universe sp500 \
	--strategy momentum \
	--allocation minimum_variance \
	--macro-regime arima \
	--sizing compound \
	--cash-policy yield_curve

shiny-alpha frozen-strategy freeze momentum-v1 \
  'C:\Users\yh\Documents\shiny alpha v3\data\experiments\backtests\20261203T121623Z_247d655b\20261205T062530Z_b8acb52e'

shiny-alpha frozen-strategy plan momentum-v1 \
  "$SNAPSHOT_ID" --asof 2026-11-30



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

# selection
rank
low_variance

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



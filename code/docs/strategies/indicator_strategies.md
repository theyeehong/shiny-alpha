# RSI and Bollinger Band strategies

Both strategies evaluate regular-session closing prices and place whole-share
targets for the next regular open. Each strategy can run on either
`--universe sp500` (historical S&P 500 membership) or `--universe all`
(eligible U.S. stocks in the snapshot). Universe membership filters new
entries. Positions continue to use their indicator exit after a membership
change.

## RSI pullback in an uptrend

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy rsi --allocation equal_weight
```

Edit [the RSI profile](../../configs/experiments/sp500_rsi.toml) or copy it
and pass the copy to `--experiment`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `rsi_period` | 14 | Wilder RSI period in sessions |
| `rsi_entry` | 30 | Enter when RSI is strictly below this level |
| `rsi_exit` | 50 | Exit when RSI reaches or exceeds this level |
| `rsi_trend_sessions` | 200 | Simple moving average of split-adjusted closes |

For entry, the close also needs to be above the trend average. A held stock
exits when RSI reaches the recovery level or its close reaches or falls below
the trend average. When entry signals compete for slots, lower RSI ranks first.

RSI is `100 × average gain / (average gain + average loss)`, where gains
and losses are magnitudes of close-to-close moves. Wilder smoothing starts
with simple averages of the first period's moves. Each subsequent average
adds one period fraction of the difference between the new observation and
the previous average. A flat window with zero gains and losses has RSI 50.
Before the first decision, the scanner processes up to the largest required
window, including ten RSI periods for warm-up. A missing price session resets
that stock's indicator history.

## Bollinger Band reversal

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy bollinger --allocation equal_weight
```

Edit [the Bollinger profile](../../configs/experiments/sp500_bollinger.toml)
or use an experiment copy.

| Setting | Default | Meaning |
| --- | --- | --- |
| `bollinger_period` | 20 | Moving-average and dispersion window in sessions |
| `bollinger_width` | 2.0 | Number of standard deviations on each side |

The lower and upper bands are the simple moving average of split-adjusted
closes minus and plus the width times their population standard deviation.
The decision close is included in the window. Enter at or below the lower
band and exit at or above the upper band. A zero-width band generates neither
signal. Candidates further below the average in standard-deviation units
rank first.

## Position and execution settings

The profiles start with USD 5,000 and allow up to five long positions, each
with a 20% target cap and a 2% sizing cash reserve. Price, liquidity and
snapshot instrument category filters apply to new entries. Existing positions
retain their share counts until their own exit. The close determines entry
budgets using available cash and estimated net proceeds from scheduled sales.
At the next open, sales run before buys. Gaps can cause a target to be
rejected for insufficient cash. A failed exit can also block a replacement
when the portfolio is full. Exit reasons are recorded on filled sell orders.

The signal uses split-adjusted closes and the simulation models fees, slippage,
dividends and corporate actions separately. Neither profile adds a price
stop-loss. Final holdings are marked at the end of the run.

## Fixed-notional entries

Add `--sizing fixed_notional` to use the same dollar budget for every new
position, or `--sizing both` for linked compound and fixed-notional runs.
The default is compound. Set `entry_budget` in either strategy's TOML or pass
`--entry-budget 1000` to override it for a fixed or paired run.

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy bollinger \
  --allocation equal_weight --sizing both --entry-budget 1000
```

Each fixed entry gets its own fee-inclusive budget even when several stocks
qualify on one day. The prior close determines the whole-share quantity and
the next open fills it if the modeled cost fits the budget. The holdings
limit and ordinary exit rules still apply. The chosen allocation weights the
compound run. Fixed entries use equal dollar budgets per position.

Available trading cash is reset before the open when there are new buy
targets. Each reset is recorded in `funding.csv`; unused cash and proceeds
stay in the account until a later reset. The budget for new positions is
independent of gains and losses. PDFs and the dashboard show cumulative and
calendar P&L in USD after fees, slippage, withholding and removal of external
transfers. Paired runs also show the compound account's return charts.

## Benchmark batched indicators

Use `indicator-bench` to measure indicator calculations over the local stock
prices before changing a strategy's execution path. The benchmark computes
the Bollinger center and population standard deviation, Wilder RSI and
annualized sample volatility of log returns. Any Bollinger width can use the
same center and spread. Calculations reset when a price is missing or invalid.
The command shares one pre-start warm-up across the requested periods.
Python callers can use `IndicatorBatch.calculate()` to get session-by-ticker
arrays and `bollinger_bands()` to apply different widths to those arrays.

In the Ubuntu project environment, use the optional CUDA dependencies for a
CPU/GPU comparison. GPU access requires WSL 2 and a compatible Windows
NVIDIA driver. The CUDA extra selects NumPy below 2.5 because the Numba-CUDA
compiler still uses `numpy.row_stack`, which NumPy 2.5 removed. Reinstall the
extra if an existing environment hits this error.

```bash
python -m pip install -e ".[research,indicator-cuda]"
nvidia-smi

NUMBA_NUM_THREADS=8 shiny-alpha indicator-bench "$SNAPSHOT_ID" \
  --start 2024-01-01 --end 2024-12-31 --backend both --threads 8 \
  --bollinger-periods 10 20 40 --rsi-periods 7 14 21 \
  --volatility-periods 21 63 126
```

Use the `indicators` extra and `--backend cpu` for a CPU-only benchmark.
`--threads` sets DuckDB query threads and `NUMBA_NUM_THREADS` sets compiled CPU
calculation threads. The JSON output separates reads, initial compilation,
calculation and parity checks. CUDA calculation timings include copies in both
directions. In `both` mode every returned value is compared within tolerance.
The benchmark covers feature calculations and prints their timing and coverage.

## Use batched indicators in a backtest

RSI and Bollinger accept `--indicator-backend cuda` to calculate indicators
on the GPU. Choose `--indicator-backend batched_cpu` for the same batched
calculation on the CPU, or `--indicator-backend cpu` for the original
incremental signal implementation. The original CPU backend is the default.

```bash
NUMBA_NUM_THREADS=8 shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe sp500 --strategy bollinger --allocation equal_weight \
  --start 2024-01-01 --end 2024-12-31 --indicator-backend cuda --no-telegram
```

The batched path prepares each ticker's indicators in chronological order,
with the same initial warm-up and missing-session resets as the original
signal. Decisions receive only their own session's features. The portfolio
engine applies historical membership, holding limits, order execution,
fees, and corporate actions as usual. CUDA covers the indicator math. Data
reads, the liquidity filter, and portfolio accounting run on the CPU.

The run manifest records the backend and device. The profile reports
`indicator_prepare` separately from `simulation`; add both stages when
comparing with the original CPU run. Check the order and equity ledgers on
your date range when comparing backends. Different floating-point rounding
can affect decisions close to a threshold or tied ranking.

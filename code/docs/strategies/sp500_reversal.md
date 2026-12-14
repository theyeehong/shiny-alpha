# S&P 500 short-term reversal

```bash
shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe sp500 --strategy reversal --allocation equal_weight
```

The default signal ranks stocks from weakest to strongest by their trailing
five-session total return. It uses fully adjusted closing prices at the decision
close and five market sessions earlier, which requires six closing observations.
The five lowest-return eligible stocks become the target basket. The rule is
relative to other S&P 500 members, so it can select stocks with positive returns
after a broad rally. If fewer than five qualify, it uses the available selections
subject to the position cap.

The strategy starts from a decision at the close before the first backtest
session. After that, it ranks stocks at the last close of each trading week
and trades at the next regular open. It remains long-only and holds the
portfolio between rebalances. Membership is resolved historically at each
decision date. The price, liquidity, history and risk eligibility checks are
shared with the equity momentum strategy.

The [experiment profile](../../configs/experiments/sp500_reversal.toml) sets
USD 5,000 starting capital, five positions, a 25% target weight cap, a 2% sizing
cash reserve, and 10 basis points of slippage per side. Change
`reversal_lookback_sessions`, `holdings` or `rebalance` in an experiment TOML
and pass it with `--experiment` to test a different setup. The CLI also accepts
`--allocation inverse_volatility`.

`targets.csv` stores the negative of the trailing return as `score`, so a
5% decline has a score of +0.05. The dashboard, PDF, fee model, corporate-action
handling and accounting replay use the shared equity backtest.

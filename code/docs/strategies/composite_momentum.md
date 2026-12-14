# Composite momentum

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe all --strategy composite_momentum \
  --allocation equal_weight --sizing both
```

Edit [composite_momentum.toml](../../configs/experiments/composite_momentum.toml)
to choose at least two distinct `lookback_months` greater than `skip_months`.
The default is `[3, 6, 12]`. Use `--experiment` to test a copy of the profile.

At each decision close:

1. Apply the specified universe and the baseline momentum eligibility rules.
   Every candidate needs valid history for every lookback.
2. For each lookback, compute the total return from fully adjusted closes
   between the configured start and skip anchors. With month-end anchors and
   a one-month skip, the six-month signal uses the closes at months *t−6*
   and *t−1*.
3. Rank returns from lowest to highest within that eligible universe. Map
   zero-based ranks to `rank / (number of stocks - 1)`. Tied returns receive
   their average rank. A sole eligible stock receives 0.5.
4. Average the percentiles with equal weight and select the highest scores.
   Tied composite scores are ordered by permanent security ID, then ticker.

Regular rebalances execute at the next open. Fixed-notional sizing keeps
the shares of retained names and uses the configured fee-inclusive budget
for each new position. The default entry budget is USD 1,000.

The default profile uses CUDA for trailing returns, liquidity, and volatility.
Cross-sectional ranks and portfolio execution run on the CPU. Use
`--indicator-backend cpu` for the DuckDB calculation or `batched_cpu` for
the batched calculation on CPU.

Each sizing mode produces one performance and one trade report. With
`--sizing both`, the two portfolios are linked in the dashboard and share a
timing PDF. `targets.csv` stores each selected stock's composite score on a
0 to 1 scale.

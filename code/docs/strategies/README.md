# Strategies

| CLI selector | Guide | Entry and exit |
| --- | --- | --- |
| `momentum` | [Equity momentum](momentum.md) Â· [config](../../configs/experiments/momentum.toml) | Rank stocks on historical momentum and rebalance at the next open. |
| `composite_momentum` | [Composite momentum](composite_momentum.md) Â· [config](../../configs/experiments/composite_momentum.toml) | Average percentile ranks across lookbacks and rebalance into the highest-scoring stocks. |
| `reversal` | [S&P 500 short-term reversal](sp500_reversal.md) | Rebalance weekly into the five historically eligible members with the weakest recent returns. |
| `rsi` | [RSI pullback](indicator_strategies.md#rsi-pullback-in-an-uptrend) | Buy a low RSI in an uptrend. Sell on RSI recovery or a trend break. |
| `bollinger` | [Bollinger Band reversal](indicator_strategies.md#bollinger-band-reversal) | Buy at the lower band and sell at the upper band. |
| `overnight` | [SOXL overnight](soxl_overnight.md) | Buy at each eligible close and sell at the next open. |
| `overnight_down_day` | [SOXL down-day overnight](soxl_overnight_down_day.md) | Buy only at the close of a down session and sell at the next open. |

See [universe and strategy selectors](../strategy_universe.md) for the supported universes and how to register a strategy.

The [macro regime filter](macro_regime.md) is optional for any stock strategy.

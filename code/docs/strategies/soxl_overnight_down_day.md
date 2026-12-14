# SOXL down-day overnight

```bash
shiny-alpha backtest "$SNAPSHOT_ID" \
  --universe funds --strategy overnight_down_day --allocation equal_weight
```

Enter long at the regular close when that session's `close / open - 1` is
strictly negative. Open and close use the same split-adjusted price units.
For example, an open of $50 and close of $49 triggers an entry. A close at or
above $50 leaves the strategy in cash for the night. The prior close is irrelevant
to the entry rule.

Sell the whole position at the next regular session's open, including after
weekends and holidays. A new qualifying close can start another trade on the same
day as an exit. The last in-period session can close a position at its open.

The simulation uses the final close to decide and size the entry at that same
close. Treat that fill as idealized when interpreting the results.

The CLI runs both compound and fixed-notional sizing by default. The supplied
experiment carries over the capital, budget and execution settings from the
local [SOXL overnight baseline](soxl_overnight.md) at the time this variant was
added. Use `--daily-budget` to override the fixed-entry budget, or
`--sizing fixed_notional` to run only that method. Fixed sizing resets its budget
before a qualifying entry. Fees, slippage, whole-share sizing and dividend
accounting follow the same settings as the baseline.

The PDF and dashboard include a price-only calendar for this signal. It
compounds each qualifying overnight's close-to-next-open return by exit date.
Nights skipped by the signal contribute zero. The funded P&L charts use the
orders that actually filled in the simulation and their modeled costs.

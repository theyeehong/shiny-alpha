# Earnings-yield value

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy value \
  --allocation equal_weight --macro-regime ridge
```

Set holdings, capital and the filing-age limit in
[value.toml](../../configs/experiments/value.toml). The initial setup holds
up to five equal-weight positions and uses the shared Moomoo fee profile,
the usual 2% cash reserve, and SPY as the benchmark. Choose `--universe all`
to rank the wider common-stock universe or `--macro-regime off` for a
separate value-only comparison with the same dates and allocation.

## Signal and execution

- Use the most recently filed Sharadar `ART` trailing twelve-month common
  earnings, in USD. The filing date must be strictly before the signal date
  and no more than 180 calendar days old by default. If several fiscal
  periods were filed on the same date, use the most recent period.
- Divide common earnings by market cap on the decision session. Convert
  market cap from its documented catalogue units into USD. Positive
  earnings and a positive same-day market cap are required. A newer
  loss-making or missing earnings row makes the stock ineligible until a
  qualifying filing becomes available.
- Use the provider's fundamentals-to-equity permanent security identity.
  Skip unresolved identities and conflicting earnings or cap observations.
  The regular common-stock, price, liquidity and price history filters apply.
- Apply the existing historical membership and Ridge filters. Then rank the
  eligible stocks together by descending earnings yield. Ridge controls
  sector eligibility and does not change the score formula.
- Rank at the last benchmark close of each calendar quarter. The next market
  open handles entries, exits and weight changes. Cash is held until that
  first scheduled opening if the simulation starts mid-quarter. Ridge regime
  changes affect the rankings at quarterly decisions.

`targets.csv` shows the earnings yield in the `score` column as a fraction
such as `0.10` for 10%. `decisions.csv` records the Ridge decision used.
The filing cutoff avoids using same-day and future filings. The downloaded
snapshot does not provide a historical audit trail of vendor ingestion
timestamps. A failed or unresolved corporate event uses the usual backtest
diagnostics.

This initial implementation uses the CPU and compound sizing.

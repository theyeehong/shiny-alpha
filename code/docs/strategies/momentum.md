# Equity momentum

This research baseline uses your existing normalized datasets. Telegram delivery uses the bot settings in `.env` when configured.

## Setup

From `code/`:

```bash
source venv-linux/bin/activate
python -m pip install -e ".[research,reports,dashboard]"
python -m unittest discover -s tests -v
```

For the profile's CUDA backend, install the `indicator-cuda` extra. To run on CPU, pass `--indicator-backend cpu`.

## Run and compare

Use your completed snapshot ID. The latest research-check report for the normalized generation must pass. Resolve structural errors first; warnings are saved with the experiment.

```bash
SNAPSHOT_ID="20261123T084100Z_68e8fdbf"
shiny-alpha backtest "$SNAPSHOT_ID" --universe all --strategy momentum --allocation equal_weight
```

A successful single-lookback, single-sizing run creates `backtest_report.pdf`, `backtest_trades.pdf` and `backtest_timing.pdf`
with provenance beside the experiment's CSV ledgers, metrics and Markdown
summary. PDF support is checked before simulation starts. Use `--no-pdf` to skip
this export. The separate `shiny-alpha report SNAPSHOT --run EXPERIMENT_ID`
command generates or retries the PDFs from saved results without rerunning the
strategy. See [PDF reports](../pdf_reports.md) for the report contents and examples.

For monthly momentum and composite momentum, end the run on the month-end
session to see **Next rebalance** near the top of `report.md`. It lists the
selected stocks, their target shares and the changes from simulated holdings
for the next regular open. Each lookback or sizing run has its own plan.
The preview uses the decision close and stays separate from executed trades
and performance. An end date earlier in the month shows when the plan becomes
available.

### Compare lookbacks and sizing

Edit [momentum.toml](../../configs/experiments/momentum.toml) to choose the horizons.

```toml
lookback_months = [6, 12]
skip_months = 1
indicator_backend = "cuda"
entry_budget = 1000
```

Every lookback must be greater than `skip_months`. The skip, decision schedule
and other profile settings apply to each independent portfolio. A single
integer such as `lookback_months = 12` runs one horizon.

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy momentum \
  --allocation equal_weight --sizing both --entry-budget 1000 --indicator-backend cuda
```

`--sizing compound` is the default. `--sizing fixed_notional` gives each new
position a USD 1,000 fee-inclusive budget by default. Positions that remain
selected keep their shares. Positions that drop out target a full sale at the
next open. Fixed-notional uses equal dollar budgets even when the compound
run uses inverse volatility.

CUDA computes momentum scores, average dollar volume and volatility for the
scheduled decisions. The portfolio simulation and order accounting run on the
CPU. Use `--indicator-backend cpu` for the original DuckDB feature calculations.
A sweep runs each lookback and sizing combination separately. The output includes
performance and trade PDFs for each run, one timing PDF and
`backtest_momentum_comparison.pdf`. The comparison PDF and dashboard show
compound return in percent and fixed-notional net P&L in USD.

### Retry an interrupted sweep

Add `--resume` to the original command. The retry checks local completed
portfolios against the same snapshot, settings, source code and reviewed
inputs. When exchange-exit notices were added, portfolios that had related
targets, orders or holdings after the announcement must be rerun. Reused
portfolios retain the original ledgers and list their source run in the new
manifest. Any unfinished or affected portfolio runs from its configured start.

Open the local Streamlit dashboard with `shiny-alpha dashboard` to inspect
completed results. See [dashboard](../dashboard.md).

The same signal can use another constructor without editing the engine:

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe all --strategy momentum --allocation inverse_volatility
```

Select universe and strategy independently:

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe sp500 --strategy momentum --allocation inverse_volatility
```

`--universe all` preserves the existing category, price, liquidity and history
filters. `sp500` adds historical membership at each decision close. Both equity universes support the momentum strategy.
See [universe and strategy selectors](../strategy_universe.md) for source timing,
audit fields and extension instructions.

Each command creates a separate experiment. Compare the source normalization IDs, period and settings before comparing results. The constructor context also exposes a past-only returns window so covariance-based allocation can be added through the same interface later. Mean-variance optimization is not implemented in this release.

Override dates or use a custom experiment file:

```bash
shiny-alpha backtest "$SNAPSHOT_ID" --universe all --strategy momentum --allocation equal_weight --start 2010-01-01 --end 2025-12-31
shiny-alpha backtest "$SNAPSHOT_ID" --universe all --strategy momentum --allocation equal_weight --experiment configs/experiments/my_momentum.toml
```

The supplied baseline uses USD 5,000, a 2000-2025 research window, monthly rebalancing, ten selections, a 2% sizing cash reserve, USD 5 minimum raw price, a USD 5 million average daily dollar-volume filter, 10 basis points slippage per side and SPY as reference benchmark. Change settings in the experiment TOML rather than rewriting strategy code.

## Signal and universe

Momentum ranks the ratio of fully adjusted closes between calendar month-end anchors twelve months and one month before the decision month, minus one. At a January execution following a December decision, this uses the prior November-end close divided by the December-end close a year earlier. Weekend month ends map to the last benchmark session of that month, rather than preserving the calendar day number. This follows the prior-month exclusion convention described by [Kenneth French](https://mba.tuck.dartmouth.edu/pages/Faculty/ken.french/Data_Library/det_10_port_form_pr_12_2.html); this small constrained portfolio is not a replication of his decile portfolios.

`momentum_anchor="month_end"` uses the latest completed monthly signal period. An initial decision in the middle of a month therefore uses the previous completed monthly period. `rolling_calendar` instead uses same-day calendar-month offsets. Anchor convention and rebalance frequency are separate settings; weekly trading can retain monthly signals.

The implementation requires a valid observation on every benchmark session from the momentum start anchor through the decision cutoff, plus complete liquidity and volatility windows. Liquidity uses the trailing mean of split-adjusted Close times split-adjusted Volume. Volatility is the annualized sample standard deviation of trailing daily log adjusted-close returns. All feature queries stop at the decision date.

Eligibility never uses today's delisted flag, market cap, index membership or listing exchange. Stable security identities come from the source metadata. The example limits instruments to metadata categories containing `Domestic Common Stock`; it does not include ADRs or preferred shares by default. Category labels are snapshot classifications, not reconstructed historical classifications. Review category coverage before broadening or removing this filter.

Verified source-label aliases use [the same identity lookup as research checks](../research_checks.md). Price histories retain their original labels, while the permanent ID links metadata and routes canonical corporate actions to the held price symbol. Source rows are not dropped or renamed in place. Mixed-label histories and ambiguous identities require explicit consolidation.

Eligible securities are ranked by score with stable-ID tie breaks, then the top configured count is passed to the constructor. Equal weight is the initial constructor. Inverse volatility is a second working implementation. A 20% weight cap permits these methods to differ with ten selections; a 10% cap on exactly ten fully invested holdings would force equal weights. Caps apply to target weights at the decision date; price drift can change realized weights. If position caps prevent full investment, the remainder stays cash.

## Orders and portfolio accounting

Targets are computed after the decision close using then-known net asset value and raw closing prices. Whole-share buy quantities are fixed before the following session. At execution, the model imputes raw opening prices using `Open * CloseUnadj / Close`, then applies adverse slippage. The imputation is described by [Sharadar](https://sharadar.com/docs/faqs).

A ranked candidate can receive a zero-share target when its allocation cannot fund one whole share at the decision close. It remains in `targets.csv` for diagnosis. An unheld zero target creates no order or corporate-action accounting obligation, so it is excluded from the active price/action checks. Held positions remain active even when their target is zero for liquidation. Positive pending targets receive split adjustments before execution; an initially zero target is not resized using a cheaper post-split opening price.

Sells run before buys. Orders that exceed cash at their actual simulated fill are rejected in full; they are not resized by looking at the opening price. Rank order determines buy priority. Missing candidate opening bars reject those orders. Missing held closing marks stop the run; prices are not forward-filled and delisted positions are not exited using a future last-price date.

Supplied split ratios update share quantities and pending targets. The raw/split-adjustment factor change is validated using intervals propagated from both dates' raw and split-adjusted closes and `source_price_tick`. The existing residual allowance remains 0.3% relative or 0.003 absolute ratio units outside that interval. A missing action implies an expected ratio of one; a discrepant factor outside the permitted range stops the run rather than inferring a split. Corporate-action-created fractional shares are retained; whole-share buys remain the default. Selling these fractions assumes the security is supported for fractional trading by the broker.

This accounts for low split-adjusted prices such as MNST's USD 0.116 and USD 0.107 on 2004-07-08/09. Rounding produces an apparent factor change of about 0.37%, while an unchanged factor fits the source precision interval. When source precision permits a change that the old fixed-tolerance check would reject, an additional `split_factor_rounding` diagnostic records the implied factor ratio, precision interval and supplied action ratio with zero cash. The diagnostic does not alter shares; only supplied split events do so.

Cash dividends belong to holders from before the ex-date opening; selling on the ex-date retains entitlement and buying then does not create entitlement. The research model credits net dividend cash at ex-date **close**, not the actual payment date. The default 30% withholding is a configurable scenario, not a determination of the user's tax status. The [IRS describes the general 30% or treaty-reduced treatment](https://www.irs.gov/publications/p519).

With `dividend_basis="auto"`, the runner uses declared provider units when available. Sharadar's source definition specifies split-adjusted cash dividends, so their raw value is validated against adjacent price-adjustment bounds rather than statistically choosing a unit interpretation. Reconciliation permits the larger of USD 0.02 per raw share or 5% of the implied cash amount outside that interval. Unknown-source auto mode still compares both bases and stops if materially different interpretations fit. Explicit `raw` or `split_adjusted` configuration takes priority. The selected basis and provider policy are recorded. Adjusted prices affect signals/validation; portfolio marks remain raw and dividend cash is credited once.

`source_price_tick=0.001` is the source price rounding increment, in the units of each supplied price field, assuming nearest-increment rounding. This default reflects the three-decimal prices observed in this Sharadar snapshot and is saved in the experiment configuration. For another source or precision, configure the increment explicitly. The check propagates half an increment through both dates' split-adjusted and fully adjusted closes and the current raw close, rather than applying a fixed raw-share rounding allowance. Historical split factors can amplify tiny adjusted-price rounding errors. TSCO on 2002-07-05, for example, implies about USD 0.073 per raw share from rounded quotes despite having no distribution action; zero is inside its propagated precision interval.

Unexplained positive or negative changes beyond the rounding interval plus USD 0.02 per raw share stop the run. A tolerated implied change larger than USD 0.02 is recorded as an `adjusted_price_rounding` diagnostic in `actions.csv`, with the interval and zero cash. No synthetic dividend is credited and raw closing marks are unchanged. Distributions smaller than the source resolution cannot be ruled out using prices alone; supplied action records remain necessary. Prices too close to zero to form a positive denominator interval stop validation.

For a verified one-row adjusted-close discrepancy, `configs/data/action_reviews.toml` can record a correction by permanent security ID and date. The source adjusted close must match the reviewed value, and the raw and split-adjusted closes must both match the verified close. Equities use the corrected view for signal inputs and action validation. The manifest records applied corrections and their evidence. The original Parquet remains available for inspection.

Acquisition cash and stock consideration are additive. The downloaded provider definitions identify acquisition/delisting dates as the target's **last trade date**. The engine preserves that trading session and applies terminal consideration before the following benchmark session opens. This is an accounting timing assumption; actual delivery and settlement delays are not supplied. Split and dividend ex-dates retain their existing timing.

Only `acquisitioncash` and `acquisitionstock` specify consideration per raw target share. `acquisitionby` identifies the acquired company and `acquisitionof` identifies the acquirer; their values are company market capitalization in USD millions, never per-share cash. An acquirer's relationship record does not close its position. A target relationship without supported consideration still stops a held position. For example, OPTX1's 2000-05-12 records specify 0.9 GLW shares per OPTX1 share; conversion is modelled before the 2000-05-15 opening, with source and accounting dates recorded separately.

Ambiguous linked same-session events, including a split or dividend in the receiving security, stop the run pending explicit ordering. Metadata-only name/ticker/classification events do not generate cash. Surviving stock receipts remain in the account until sold by a later rebalance policy.

Stock spinoffs are supported when the parent has a paired `spinoff` ratio and
`spinoffdividend` valuation for the same receiving security on the effective
session. The ratio is interpreted as raw child shares per raw parent share.
Entering holders receive the child
shares before that opening and retain the parent. Buying the parent on that
date creates no entitlement; selling the parent retains the receipt. Fractions
are retained under the existing corporate-action fractional-share assumption.
`spunofffrom` is a child relationship label and does not issue stock again.

The adjustment check compares the source valuation in raw and split-adjusted
parent-share units and validates the result against the parent price change.
Materially ambiguous or unreconciled valuations stop the run. For the 2001
Enterasys distribution, Sharadar's 63.44 in adjusted units converts to 7.93
USD per raw parent share. The share distribution ratio is independent of that
conversion.
If a cash dividend occurs simultaneously, only the cash component is credited
and subjected to configured withholding. `spinoffdividend` is never credited
as cash. Actual raw receiving prices are required for portfolio marks; their
market value can differ from the source's distribution valuation. Actual share
delivery lags, cash-in-lieu, in-kind distribution taxes and tax cost-basis
allocation are not modelled.

Stock receipts from spinoffs and acquisitions are added to frozen child targets
so a pre-event rebalance does not silently sell them. Any previously planned
order for an existing child position keeps its original quantity delta. A
later decision can target the receipt's sale using the normal strategy policy.

For the reported GGP event on 2010-11-10, the local source records specify
0.098344 HHH shares per GGP share and a noncash valuation of USD 3.5564 per GGP
share. Two held GGP shares therefore retain GGP and receive 0.196688 HHH shares.
The replay verified the parent's adjustment and marked HHH at its supplied
USD 36.90 raw close that session, without crediting cash.

The reviewed DowDuPont package credits one Corteva share per three original
DD shares before applying DD's 1-for-3 reverse split. Both legal events took
effect June 1, 2019, and are applied at the June 3 open in the simulation.
The review in `configs/data/settlement_reviews.toml` pins the original Sharadar
rows and requires them to match before using the filed order and share ratios.
Fractions remain in the modeled holdings under the existing research policy.

Unsupported held actions, unresolved delistings, acquisition elections,
unpaired/invalid spinoff records, missing receiving prices and ambiguous linked
economic events still stop the run. A parent split/terminal event combined
with a spinoff, or a same-session split/dividend/terminal event in the receiving
security, requires explicit ordering. A stopped run has partial ledgers and no
complete-period metrics. Never label an incomplete run's return as the backtest
result.

## Sourced terminal outcomes

If terminal consideration is missing and you have verified the actual net cash recovery and effective accounting date, supply a separate TOML file:

```toml
[[events]]
ticker = "EXAMPLE1"
date = 2020-06-01
net_cash_per_share = 0.0
reason = "Replace with an actual researched source/reference and explain the recovery and date."
```

Set `outcome_overrides="configs/experiments/verified_outcomes.toml"` in the experiment. This overrides that security's source events for the effective session and settles the holding in net cash. Manual dates are explicit accounting dates and are not shifted like provider last-trade dates. The amount is per raw share held entering that session; if a split and exit coincide, establish the equivalent pre-split amount explicitly. Do not use zero merely because a price is absent, and do not backdate final proceeds to before they were available. The override file hash and cash journal are saved with the run. Overrides never filter future universe membership.

## Fee model and cost assumptions

The model is a constant current-schedule scenario based on [Moomoo Malaysia's published schedule](https://www.moomoo.com/my/support/topic9_136?from_platform=4&lang=en-us&platform_langArea=my), checked 18 November 2026. Components include commission/platform, settlement, sell SEC/TAF, CAT, and stamp duty, with separate rules for orders below one share. This is not a historical reconstruction or an exact broker statement.

Two inputs are explicitly assumed: fixed USD/MYR 4.50 for stamp conversion and SST of 8% on commission plus platform charges. They are not a current FX quotation or confirmation of the account's SST treatment. Reconcile tax base, FX, rounding and account promotions against statements before interpreting costs as executable-account estimates. Rounding assumptions, component rates and source URL are in the fee TOML and saved output. Settlement remains bounded by its notional cap even below one cent.

The profile applies the NMS CAT rate uniformly. ADR custody fees, reorganizations, promotions, interest and historic rate changes are excluded. Sale cash is economically available for same-session buys; settlement restrictions and cash-in-lieu mechanics are not modelled. These assumptions should be changed or extended as deployment requirements develop.

## Reports and reproducibility

```text
data/experiments/backtests/<SNAPSHOT_ID>/<EXPERIMENT_ID>/
|-- manifest.json
|-- report.md
|-- metrics.json             # Complete runs only
|-- decisions.csv
|-- targets.csv
|-- orders.csv
|-- holdings.csv
|-- actions.csv
`-- equity.csv
```

The manifest records the exact normalized generation, input hashes, research report hash, universe/strategy settings, fee parameters/assumptions and any override hash. Prices, fund prices, metadata and actions are integrity-checked, including hashes by default. Historical S&P 500 selection additionally verifies membership data, and registered strategies can require other tables. Source data and earlier runs are preserved.

Metrics include total return, calendar-time CAGR, annualized daily volatility, a zero-risk-free-rate Sharpe ratio and maximum drawdown, anchored to starting capital so initial fees are included. Trading totals show costs, withholding, gross cash dividends, notional and rejected orders. Final holdings are marked, not forcibly liquidated, so final liquidation costs are excluded.

The SPY reference is a gross total-return curve rebased at the first simulated opening observation. Strategy results are estimated after configured fees/withholding, while the reference excludes those costs. Cash earns zero. The benchmark's observations define sessions; this release does not independently reconstruct exchange calendars or trading-halt availability.

Begin with the supplied baseline, inspect actual ledger/diagnostic output, and keep subsequent parameter choices separate from an untouched validation period.

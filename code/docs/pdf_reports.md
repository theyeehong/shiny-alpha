# Saved backtest PDF reports

From `code/` with `venv-linux` active, install the optional PDF dependency:

```bash
python -m pip install -e ".[research,reports,dashboard]"
python -m unittest discover -s tests -v
```

## Automatic PDFs after a successful backtest

The normal backtest command generates PDFs after saving
and closing its ledgers, metrics and final manifest:

```bash
shiny-alpha backtest "20261117T101257Z_b57cef2a" --universe all --strategy momentum --allocation equal_weight
```

With `--cash-policy yield_curve`, the closed trades table shows the 12-month
recession probability, risk band, spread and cash target at each buy and
sell decision. The allocation pages show actual closing cash.

The run folder contains `backtest_report.pdf`, `backtest_trades.pdf` and
`backtest_timing.pdf`, with their provenance files and the original CSV ledgers.
Compound reports have a full page for capital growth, inflation, the fed funds
rate and the 10-year minus 3-month Treasury spread on a common date axis. The
chart uses saved regime values and cash-policy spreads when recorded. For other
series it uses point-in-time observations from the published local FRED/ALFRED
snapshot and records the source in the report provenance. Missing data leaves
a gap or an unavailable panel. Shading marks periods of yield-curve inversion.

The backtest command prints the clickable run-folder URI. Open
the [dashboard](dashboard.md) manually with `shiny-alpha dashboard`.
For paired sizing runs, each sizing mode has its own performance and trade PDFs
in its run folder. The printed folder also has the shared timing PDF.
Saved-ledger reports need the reports extra. The first uncached
overnight price-calendar build additionally needs the research extra and the
experiment's pinned local normalized fund files.
PDF support is checked before a long simulation starts, so a missing reporting
dependency is reported immediately. Explicitly skip the PDF when desired:

```bash
shiny-alpha backtest "20261117T101257Z_b57cef2a" --universe all --strategy momentum --allocation equal_weight --no-pdf
```

A failed simulation retains its diagnostics and does not publish a complete-period
PDF. A PDF rendering failure after a successful simulation returns an error with
an exact `shiny-alpha report ... --run ...` retry command. The simulation remains
complete with its metrics and CSVs intact; it need not be rerun. PDF generation
never changes the final manifest after hashing it.

## Reading the trade PDF

- The first section matches each filled sell to the oldest available buy lots
  for that sizing mode and shows both dates on one row per matched portion.
  Rows follow buy date, symbol, then sell date. Partially sold lots use the proportional
  buy cost and both fees. Net return is the net sale proceeds minus the
  fee-inclusive buy cost, divided by the fee-inclusive buy cost.
- Green rows have a positive net return; red rows break even or lose money.
  Each closed trade shows the sector from the run's pinned Sharadar metadata
  and the inflation and fed funds values used at the **buy decision**, with
  their high/not-high labels and cutoffs. Older runs without macro decisions,
  runs with the macro filter off, and unavailable sector data show a dash.
  Sector lookups use the local normalized tickers files with the research extra.
- The closed-trade table covers filled buy and sell pairs. Open lots remain
  in the allocation and security summaries, rejected orders remain in the
  CSV, and dividends and corporate exits contribute to the security totals.
  Splits change lot quantities while preserving their cost. Shares received
  through corporate actions appear in the totals and allocations because
  those receipts have no recorded purchase price.
- The allocation pages show cash and all holdings at the close of each trade
  date, including trade dates that finish in cash.

## Reading the timing PDF

Each sizing mode lists total wall-clock time, the individual backtest stages
and any saved simulation breakdown. That breakdown distinguishes data lookup,
signal selection, allocation, execution and ledger writes. The PDF also
records the current export's performance and trade PDF generation time.

## PDF for an existing saved run

Generate the latest **completed** run for a snapshot without rerunning a backtest:

```bash
shiny-alpha report "20261117T101257Z_b57cef2a"
```

Pin the completed equal-weight baseline discussed here:

```bash
shiny-alpha report "20261117T101257Z_b57cef2a" \
  --run "20261119T145207Z_44c9894a"
```

This creates the PDF files and their provenance files inside
that experiment directory under `data/experiments/backtests/`. Terminal paths
use the existing clickable, space-encoded display URI helper. Ordinary PDF
generation runs offline. Overnight reports
also include a capital-independent, price-only calendar. Its first build reads
saved target weights and pinned local fund Parquet; later reports use the
verified `price_returns.csv`/`price_returns.json` sidecars without a database
query. Primary experiment manifests, metrics and trade ledgers remain unchanged.
Regeneration replaces the PDFs and their provenance and creates those derivative
sidecars if needed. See [the overnight calendar definition](strategies/soxl_overnight.md#capital-independent-calendar-returns).

Optional output path, resolved relative to the current working directory:

```bash
shiny-alpha report "20261117T101257Z_b57cef2a" \
  --run "20261119T145207Z_44c9894a" \
  --output "../data/experiments/reports/momentum equal weight.pdf"
```

An explicit `--output` names the selected run's performance PDF. A linked
performance PDF uses the same stem plus its sizing mode. Each trade PDF uses
the corresponding performance stem plus `_trades.pdf`. The shared timing PDF
uses the selected performance stem plus `_timing.pdf`.

## Telegram delivery

Create a bot with BotFather if needed, open a private chat with it and send it a
message. Add the two settings to your existing `code/.env` file:

```dotenv
SHINY_ALPHA_TELEGRAM_BOT_TOKEN=123456789:REPLACE_WITH_YOUR_BOT_TOKEN
SHINY_ALPHA_TELEGRAM_CHAT_ID=123456789
```

Replace both examples with your actual values. Shiny Alpha reads the file
automatically for delivery. An exported shell value overrides the corresponding
file setting. Keep the token private. The bot's `getUpdates` response includes
`message.chat.id` after you send it a message. Successful backtests send the
recorded command first, then an album with one performance PDF and one trade
PDF per sizing mode, followed by the timing report. The command uses the arguments the
shell passed, including the expanded snapshot ID. A failed run sends its error
and command as text. A PDF export failure sends a text notification for the
saved run.

Leave both settings unset for local operation. Use `--no-telegram` to disable
all Telegram notifications for a run or `--no-pdf` to skip success PDFs and
still receive failure notifications.
Telegram accepts up to 50 MB per uploaded file.

To generate and send the PDFs for an already completed run:

```bash
shiny-alpha report "$SNAPSHOT_ID" --run "YOUR_EXPERIMENT_ID" --telegram
```

The normal `report` command generates files locally. If an upload times out,
check the Telegram chat before retrying.

Default selection uses the latest completion timestamp across allocations.
A newer inverse-volatility run can therefore become the default. Use `--run`
to pin a comparison. Failed/running experiments are excluded; explicitly
selecting either refuses to publish complete-period performance.

## Contents

1. Executive metrics, logarithmic equity chart and ledger-based findings.
2. Strategy/benchmark metrics, linear equity and drawdowns.
3. Monthly return heatmap with strategy and benchmark calendar-year returns.
4. Fee composition, annual fees, filled/rejected orders, slippage and dividends.
5. Exposure, annual trading activity, zero-share targets and ending holdings.
6. Experiment configuration, snapshot/normalization IDs and input hashes.
7. Saved research warnings, execution assumptions and corporate-action counts.
8. Saved broker assumptions and metric interpretation notes.

Long custom settings/holdings tables can continue onto additional pages.
Charts/text are vector PDF content. ReportLab is the sole reporting dependency;
no browser, plotting service or font download is needed.

## Integrity and interpretation

The reader reconciles daily cash plus position values, saved performance
statistics, trading totals and ending holdings. Inputs are hashed and checked
again before publication. The provenance sidecar includes those hashes and
the PDF hash. These checks do not independently certify the underlying
backtest model or source data.

Calendar returns compound from the preceding observation; the first period
uses initial capital and includes initial trading costs. Missing periods are
not filled. A period starting with zero equity has no percentage return.
Drawdowns include the initial-capital peak. Volatility and Sharpe annualize
with 252 sessions; CAGR uses the saved calendar-time convention. First/last
calendar periods may be partial.

Fees, slippage and withholding are already included in the strategy curve.
Do not subtract them again or treat their sum as a no-cost counterfactual.
The benchmark remains the saved gross total-return reference. A flat
cash-only tail has no invested risk exposure in this model. No round-trip
win rate is inferred from order rows.

The baseline PDF was rendered and visually checked on Windows with ReportLab
4.4.9. Run the tests in Ubuntu too. The same reporting contract supports other
allocation methods without changes to the renderer.

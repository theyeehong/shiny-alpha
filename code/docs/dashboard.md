# Interactive research dashboard

Merge the update's `code/` folder after any current backtest finishes. Install
the optional UI dependencies in `venv-linux`, from `code/`:

```bash
python -m pip install -e ".[research,reports,dashboard]"
python -m unittest discover -s tests -v
```

The backtest command prints its saved run folder. Open Streamlit manually with
`shiny-alpha dashboard` when you want to explore the run.

## Open previous experiments

```bash
shiny-alpha dashboard
shiny-alpha dashboard "$SNAPSHOT_ID"
shiny-alpha dashboard "$SNAPSHOT_ID" --run "YOUR_EXPERIMENT_ID"
shiny-alpha dashboard "$SNAPSHOT_ID" --no-browser
```

Without a run ID, the snapshot command chooses its latest completed experiment.
The app's library also lets you inspect failed/running manifests and their error
messages, without displaying partial results as complete performance.

One background server is reused per project. Its default port is 8501, with
nearby free ports tried when another service owns that port. It binds only to
127.0.0.1. Optional fixed port: `shiny-alpha dashboard --port 8510`.
Opening another run can open another browser tab; it reuses the same server.

WSL uses `wslview` or the Windows URL handler when available. A clickable
localhost URL is always printed. No market-data connection or `.env` is used.
Source ledgers are read through the same reconciled-results reader as the PDF.

## Controls

- Hover on equity: actual USD equity, cash, positions value and holding count.
- Hover on drawdown, return heatmaps, annual returns, exposure and fees.
- Drag to zoom; pan/scroll using Plotly controls; double-click to reset axes.
- Date range and logarithmic equity controls.
- Compare up to four completed runs using growth-of-100 curves, with actual
  USD equity in hover and each run's period/settings shown separately.
- Inspect/filter ledger tables and download the complete original CSVs.
- Download the PDF or generate it for an older completed run.
- Inspect saved configuration, assumptions and dividend-unit policy.

Headline metrics, calendar returns, fees and comparisons use full saved runs.
Date filters affect equity, drawdown, exposure and ledger tables. Drawdowns
retain the full-run prior peak rather than resetting when the view is zoomed.
Heatmap colours cap at +/-15%, while hover retains the full actual return.
Comparisons do not infer a shared-period ranking when dates or capital differ.
An initial equity marker is a capital anchor, not a trading observation.

Click Refresh saved runs to discover new output or invalidate the small in-memory
cache. The app reads experiment CSV/JSON files only, not the large raw/normalized
datasets. It does not rerun a strategy. Generating a PDF writes the usual PDF and
provenance sidecar, without modifying the saved simulation inputs.

## Stop the dashboard

```bash
shiny-alpha dashboard --stop
```

Closing a browser tab does not stop its server. Stop verifies the saved process
identity, start time, script, project and instance token before terminating it.
It does not terminate an unrelated process sharing an old PID or port.

Runtime process state and logs are stored under `data/cache/dashboard/`. The UI
code stays under `code/src/shiny_alpha/dashboard/`; no dashboard copy is created
per experiment. Restart the server after updating its code. Usage telemetry and
recursive file watching are disabled by the launcher.

## Dividend-unit correction included

Sharadar's downloaded ACTIONTYPES definition specifies split-adjusted cash
dividends. Auto mode now uses this declared contract, then validates the raw
amount against price-adjustment bounds. It does not choose between statistical
alternatives when the provider has already specified the units. Unknown-source
auto mode retains the ambiguity guard. Explicit configured bases take priority.

EOG's 2001-01-12 value is USD 0.00875 on the split-adjusted basis. The historical
raw/split factor is approximately four, giving about USD 0.035 per raw share.
The local replay validated this amount without relaxing the reconciliation
tolerance. The journal records `split_adjusted_source_validated`; the manifest
records requested/provider/effective unit policies. The correction applies to
all Sharadar dividends, independently of universe, strategy or allocation.

Implementation references: [Streamlit CLI](https://docs.streamlit.io/develop/api-reference/cli/run),
[Streamlit configuration](https://docs.streamlit.io/develop/api-reference/configuration/config.toml),
[Plotly hover formatting](https://plotly.com/python/hover-text-and-formatting/).
Verified with Streamlit 1.67.0, Plotly 7.1.0, app tests, managed-server tests and
a headless browser checking real hover text and drag zoom on copied saved runs.

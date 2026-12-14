"""Interactive Streamlit research workspace. Only saved completed runs are plotted."""

import argparse
from pathlib import Path
import sys

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.dashboard.data import index_runs, input_signature
from shiny_alpha.reporting.analysis import load_backtest_report


def main(project_root=None):
    import pandas as pd
    import streamlit as st
    from shiny_alpha.dashboard import figures

    if project_root is None:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument("--project-root")
        parser.add_argument("--instance-id")
        arguments, _ = parser.parse_known_args(sys.argv[1:])
        project_root = arguments.project_root
    paths = ProjectPaths.discover(project_root)
    st.set_page_config(page_title="Shiny Alpha Research", page_icon="📈", layout="wide")
    st.title("Shiny Alpha Research")
    st.caption("Explore saved backtests. Hover for values, drag to zoom, and double-click to reset a chart.")

    @st.cache_data(max_entries=4, show_spinner=False)
    def cached_report(folder, signature):
        return load_backtest_report(Path(folder))

    def load(record):
        return cached_report(str(record.folder.resolve()), input_signature(record.folder))

    def chart(figure, key):
        st.plotly_chart(figure, width="stretch", key=f"{record.key}:{start}:{end}:{logarithmic}:{key}",
                        config={"displaylogo": False, "scrollZoom": True, "responsive": True})

    runs, unreadable = index_runs(paths)
    with st.sidebar:
        st.header("Research library")
        if st.button("Refresh saved runs", width="stretch"):
            st.cache_data.clear()
            st.rerun()
        requested_run = st.query_params.get("run")
        requested_snapshot = st.query_params.get("snapshot")
        requested_partial = any(run.run == requested_run and run.snapshot == requested_snapshot
                                and run.manifest.get("status") != "complete" for run in runs)
        include_partial = st.checkbox("Show failed / running experiments", value=requested_partial)
        if unreadable:
            st.caption(f"{len(unreadable)} unreadable manifests were skipped.")
        snapshots = sorted({run.snapshot for run in runs}, reverse=True)
        requested_snapshot = st.query_params.get("snapshot")
        snapshot_index = snapshots.index(requested_snapshot) if requested_snapshot in snapshots else 0
        if not snapshots:
            st.info("No saved experiments found.")
            return
        snapshot = st.selectbox("Snapshot", snapshots, index=snapshot_index)
        available = [run for run in runs if run.snapshot == snapshot
                     and (include_partial or run.manifest.get("status") == "complete")]
        if not available:
            st.info("No completed experiments in this snapshot. Enable incomplete experiments to inspect diagnostics.")
            return
        by_key = {run.key: run for run in available}
        requested_run = st.query_params.get("run")
        initial_key = next((run.key for run in available if run.run == requested_run), available[0].key)
        key = st.selectbox("Experiment", list(by_key), index=list(by_key).index(initial_key),
                           format_func=lambda choice: by_key[choice].label)
    record = by_key[key]
    st.query_params["snapshot"], st.query_params["run"] = record.snapshot, record.run
    config = record.manifest.get("configuration", {})
    st.subheader(f"{config.get('strategy','momentum').replace('_',' ').title()} · {config.get('universe','all')} · {config.get('allocation','unknown').replace('_',' ')}")
    st.caption(f"Experiment {record.run} | Snapshot {record.snapshot}")
    if config.get("strategy") == "momentum" and "lookback_months" in config:
        st.caption(f"Momentum lookback {config['lookback_months']} months")
    st.caption(f"Cost scenario: {record.manifest.get('cost_scenario', 'standard').replace('_', ' ')}")
    if record.manifest.get('execution_model')=='close_to_open':
        st.info('Idealized closing-price sizing: buy at the regular close, sell at the next open. Whole shares; same-day sale proceeds reused. Daily reconstructed prices are not validated broker auction fills.')
    if record.manifest.get("status") != "complete":
        st.warning("This experiment is incomplete. Partial ledgers are diagnostics, not full-period performance.")
        if record.manifest.get("error"):
            st.error(record.manifest["error"])
        st.json(record.manifest)
        return
    if record.manifest.get('execution_model')=='close_to_open':
        from shiny_alpha.reporting.price_returns import ensure_price_calendar
        try:
            ensure_price_calendar(paths,record.folder)
        except (ValueError,OSError,RuntimeError,KeyError) as error:
            st.warning(f'Capital-independent calendar unavailable: {error}')
    try:
        data = load(record)
    except (ValueError, OSError, KeyError) as error:
        st.error(f"Saved results could not be reconciled: {error}")
        return
    metrics, diag = data.metrics, data.diagnostics
    from shiny_alpha.reporting.momentum import MODE_TITLES, comparison_series, load_momentum_comparison
    try:
        comparison = load_momentum_comparison(data)
    except (ValueError, OSError, KeyError) as error:
        st.warning(f"Momentum comparison could not be reconciled: {error}")
        comparison = []
    if comparison:
        import plotly.graph_objects as go
        st.subheader("Momentum lookback comparison")
        for mode, curves in comparison_series(comparison).items():
            figure = go.Figure()
            fixed = mode == "fixed_notional"
            for months, points in curves.items():
                dates, values = zip(*points)
                figure.add_scatter(x=dates, y=values, name=f"{months} months", mode="lines",
                                   hovertemplate="%{y:$,.2f}" if fixed else "%{y:.2%}")
            figure.update_layout(title=MODE_TITLES[mode], hovermode="x unified",
                                 yaxis_tickformat="$,.0f" if fixed else ".0%")
            st.plotly_chart(figure, width="stretch", key=f"momentum-{mode}", config={"displaylogo": False})
    try:
        from shiny_alpha.reporting.sizing import load_sizing_comparison
        paired=load_sizing_comparison(data)
    except (ValueError,OSError,KeyError) as error:
        st.error(f'Sizing comparison could not be reconciled: {error}')
        return
    if len(paired)>1 or 'fixed_notional' in metrics:
        from shiny_alpha.dashboard.sizing import render_sizing_results
        render_sizing_results(paths,record,data,paired)
        return
    strategy, trading = metrics["strategy_estimated_after_costs"], metrics["trading"]
    st.caption(f"Completed and reconciled | {metrics['start']} to {metrics['end']} | {metrics['sessions']:,} sessions. Metrics below use the full saved run.")
    cards = st.columns(5)
    for column, label, value in zip(cards, ["Ending equity", "Total return", "CAGR", "Maximum drawdown", "Recorded fees"],
            [f"${strategy['final_equity']:,.2f}", f"{strategy['total_return']:.2%}", f"{strategy['cagr']:.2%}",
             f"{strategy['max_drawdown']:.2%}", f"${trading['fees_usd']:,.2f}"]):
        column.metric(label, value)
    with st.sidebar:
        st.divider()
        date_range = st.date_input("Chart date range", value=(data.equity[0]["date"], data.equity[-1]["date"]),
                                  min_value=data.equity[0]["date"], max_value=data.equity[-1]["date"], key=f"dates_{key}")
        logarithmic = st.checkbox("Logarithmic equity axis", value=True)
        st.caption("Date filters affect equity, drawdown, exposure and ledger tables. Headline metrics, calendar returns, costs and comparisons retain their full saved intervals.")
        pdf = record.folder / "backtest_report.pdf"
        if pdf.exists():
            st.download_button("Download PDF report", pdf.read_bytes(), file_name=f"{record.run}.pdf", mime="application/pdf", width="stretch")
        elif st.button("Create PDF report", width="stretch"):
            from shiny_alpha.reporting.pdf import create_backtest_pdf
            try:
                create_backtest_pdf(paths, record.snapshot, record.run, emit=lambda line: None)
                st.rerun()
            except (ValueError, OSError, RuntimeError) as error:
                st.error(str(error))
    if len(date_range) != 2:
        st.info("Choose both ends of the chart date range.")
        return
    start, end = date_range
    performance_tab, returns_tab, exposure_tab, compare_tab, audit_tab = st.tabs(
        ["Performance", "Calendar returns", "Exposure & costs", "Compare runs", "Ledgers & assumptions"])
    with performance_tab:
        chart(figures.equity_figure(data, start, end, logarithmic), "equity")
        chart(figures.drawdown_figure(data, start, end), "drawdown")
        st.caption("Strategy includes modelled costs and withholding; the benchmark is gross total return. Drawdowns retain the full-run prior peak. The first capital marker is an accounting anchor.")
        if diag["cash_only_since"]:
            st.info(f"The portfolio was entirely in cash from {diag['cash_only_since']}. Last filled order: {diag['last_fill'] or 'none'}. A flat cash-only tail has no invested market exposure in this model.")
    with returns_tab:
        chart(figures.monthly_figure(data), "monthly")
        st.caption("Colour intensity caps at +/-15%; hover values show the actual return. First and last calendar periods may be partial.")
        chart(figures.annual_figure(data), "annual")
        if record.manifest.get('execution_model')=='close_to_open':
            if data.price_returns is not None:
                st.divider()
                chart(figures.price_monthly_figure(data),'monthly_price_only')
                st.caption('Price-only overnight exposure: split-adjusted next open / previous close. Compounded by exit month. Ignores capital, whole shares, rejected fills, fees, slippage and dividends. Scheduled positive basket weights are normalized to 100%; the series continues after account depletion. This is not portfolio performance. Colours cap at +/-15%; hover shows the actual return.')
            elif data.price_returns_error:
                st.warning(data.price_returns_error)
    with exposure_tab:
        chart(figures.exposure_figure(data, start, end), "exposure")
        left, right = st.columns(2)
        with left:
            chart(figures.costs_figure(data), "annual_costs")
        with right:
            chart(figures.costs_figure(data, component=True), "fee_components")
        st.dataframe(pd.DataFrame([{"Filled orders": trading["filled_orders"], "Rejected orders": trading["rejected_orders"],
            "Slippage USD": trading["slippage_usd"], "Gross dividends USD": trading["gross_dividends_usd"],
            "Withholding USD": trading["withholding_usd"], "Zero-share selections": diag["zero_targets"]}]), hide_index=True, width="stretch")
        st.caption("Costs are already included in equity; adding fees back does not reconstruct a no-fee strategy.")
    with compare_tab:
        completed = {item.key: item for item in runs if item.manifest.get("status") == "complete" and item.key != key and item.manifest.get('configuration',{}).get('sizing_mode')!='fixed_notional'}
        choices = st.multiselect("Additional completed runs", list(completed), max_selections=3,
                                format_func=lambda choice: completed[choice].label)
        reports = [data]
        for choice in choices:
            try:
                reports.append(load(completed[choice]))
            except (ValueError, OSError, KeyError) as error:
                st.error(f"Cannot compare {completed[choice].run}: {error}")
        chart(figures.comparison_figure(reports), "comparison")
        rows = []
        for report in reports:
            settings, result = report.manifest["configuration"], report.metrics["strategy_estimated_after_costs"]
            rows.append({"Experiment": report.folder.name, "Universe": settings.get("universe","all"),
                "Strategy": settings.get("strategy","momentum"), "Allocation": settings["allocation"],
                "Start": report.metrics["start"], "End": report.metrics["end"],
                "Initial USD": report.diagnostics["initial_capital"], "Final USD": result["final_equity"],
                "Return %": result["total_return"] * 100})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption("Each curve starts at an index of 100 for its own saved interval. Dates, capital, fees and settings can differ; this is not a shared-period ranking. Hover includes actual USD equity.")
        if len(reports) > 1:
            from shiny_alpha.research.experiments import compare_runs
            comparison = compare_runs([report.folder for report in reports])
            with st.expander("Configuration and provenance differences"):
                st.json(comparison)
    with audit_tab:
        from shiny_alpha.research.experiments import read_annotations, annotate_run
        annotation = read_annotations(record.folder)
        with st.expander("Experiment name, tags and notes"):
            with st.form(f"annotations_{record.key}"):
                name = st.text_input("Name", value=annotation.get("name", ""))
                tags = st.text_input("Tags (comma-separated)", value=",".join(annotation.get("tags", [])))
                notes = st.text_area("Notes", value=annotation.get("notes", ""))
                if st.form_submit_button("Save experiment notes"):
                    try:
                        annotate_run(record.folder, name=name.strip() or None,
                                     tags=[tag.strip() for tag in tags.split(",") if tag.strip()], notes=notes)
                        st.rerun()
                    except ValueError as error:
                        st.error(str(error))
        with st.expander("Independent daily accounting replay"):
            if st.button("Replay daily cash and shares", key=f"reconcile_{record.key}"):
                from shiny_alpha.research.accounting import reconcile_ledgers
                reconcile_ledgers(record.folder, config["initial_capital"])
                st.rerun()
            audits = sorted((record.folder / "accounting").glob("*/accounting.json"), reverse=True)
            if audits:
                import json
                audit = json.loads(audits[0].read_text(encoding="utf-8"))
                current = all(data.hashes.get(name) == digest for name, digest in audit.get("input_sha256", {}).items())
                if not current or not audit.get("input_sha256"):
                    st.warning("The latest audit does not match the current ledgers. Run the replay again.")
                elif audit["status"] == "passed":
                    st.success(f"Daily replay passed: {audit['sessions_checked']:,} sessions. This verifies saved ledger consistency, not vendor completeness.")
                else:
                    st.error("Daily replay failed; inspect the diagnostic report.")
                st.json(audit)
                pnl = audits[0].parent / "daily_pnl.csv"
                if pnl.exists():
                    st.download_button("Download daily P&L decomposition", pnl.read_bytes(), file_name="daily_pnl.csv", mime="text/csv")
            else:
                st.info("This older run has no independent daily audit yet.")
        ledgers = {"Orders": (data.orders,"orders.csv"), "Holdings": (data.holdings,"holdings.csv"),
            "Targets": (data.targets,"targets.csv"), "Corporate actions": (data.actions,"actions.csv"),
            "Decisions": (data.decisions,"decisions.csv")}
        ledger = st.selectbox("Ledger", list(ledgers))
        rows, filename = ledgers[ledger]
        filtered = [row for row in rows if start <= row.get("date", row.get("decision_date", start)) <= end]
        st.dataframe(pd.DataFrame(filtered[:5000]), hide_index=True, width="stretch", height=380)
        st.caption(f"{len(filtered):,} records in the selected range; table displays at most 5,000. Download retains the entire original ledger.")
        st.download_button("Download full ledger", (record.folder / filename).read_bytes(), file_name=filename, mime="text/csv")
        with st.expander("Run settings and provenance"):
            st.json(record.manifest)
        with st.expander("Model assumptions and data warnings"):
            for warning in record.manifest.get("configuration_warnings", []) + record.manifest.get("preflight", {}).get("warnings", []):
                st.warning(warning)
            for warning in record.manifest.get("research_warnings", []):
                st.warning(warning)
            for assumption in record.manifest.get("assumptions", []):
                st.write("- " + assumption)
            if record.manifest.get("dividend_unit_policy"):
                st.json(record.manifest["dividend_unit_policy"])
        with st.expander("Stage timings and memory measurements"):
            st.json(record.manifest.get("profile", {"status": "Not recorded for this older run."}))

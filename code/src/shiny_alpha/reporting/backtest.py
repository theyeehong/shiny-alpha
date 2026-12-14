"""Stream detailed ledgers; retain only the small daily equity series for metrics."""

from collections import Counter
import csv
from decimal import Decimal
import json


HEADERS = {
    "orders": ["date", "decision_date", "ticker", "security_id", "side", "quantity", "status", "reason",
               "execution_session", "decision_session", "reference_price", "sizing_assumption",
               "reference_open", "fill_price", "notional", "fees", "slippage_cost", "cash_after",
               *[f"fee_{name}" for name in ("commission", "platform", "settlement", "sec", "taf", "cat", "stamp", "sst")]],
    "actions": ["date", "event_date", "ticker", "action", "quantity", "ratio", "new_ticker", "new_quantity",
                "gross_dividend", "withholding", "cash", "basis", "reason"],
    "targets": ["decision_date", "execution_date", "rank", "ticker", "security_id", "score", "volatility",
                "execution_session", "decision_session", "sizing_assumption",
                "average_dollar_volume", "weight", "target_quantity", "decision_close", "eligible_count",
                "signal_rank"],
    "decisions": ["decision_date", "execution_date", "eligible_count", "selected_count", "allocation", "decision_equity",
                  "execution_session", "decision_session", "sizing_assumption",
                  "strategy", "universe", "universe_size", "universe_reference_date",
                  "macro_decision_date", "macro_regime", "macro_mode", "macro_cutoff",
                  "macro_rate_month", "macro_inflation_month", "macro_feature_month", "macro_target_month",
                  "macro_rate_value", "macro_inflation_value", "macro_rate_threshold", "macro_inflation_threshold",
                  "macro_rate_training_rows", "macro_inflation_training_rows",
                  "cash_signal_date", "cash_signal_cutoff", "yield_curve_month", "yield_curve_target_month",
                  "yield_curve_spread", "recession_probability", "recession_risk", "cash_target",
                  "yield_curve_cash_target", "credit_spread_status", "credit_spread_month", "credit_spread",
                  "credit_spread_history_months", "credit_spread_lower_cutoff", "credit_spread_upper_cutoff",
                  "credit_spread_risk", "credit_spread_cash_target",
                  "allocation_status", "allocation_covariance_rows",
                  "selection", "selection_status", "selection_pool_count", "selection_history_count",
                  "selection_estimated_volatility"],
    "equity": ["date", "cash", "positions_value", "equity", "benchmark_equity", "positions"],
    "holdings": ["date", "ticker", "security_id", "quantity", "raw_close", "market_value"],
    "funding": ["date", "session", "amount", "cash_after", "reason"],
}


class ResultWriter:
    def __init__(self, folder):
        self.handles, self.writers = {}, {}
        self.equity = []
        self.funding = []
        self.credit_coverage = Counter()
        self.totals = {"filled_orders": 0, "rejected_orders": 0, "fees_usd": Decimal(0),
                       "slippage_usd": Decimal(0), "traded_notional_usd": Decimal(0),
                       "gross_dividends_usd": Decimal(0), "withholding_usd": Decimal(0)}
        for channel, header in HEADERS.items():
            handle = (folder / f"{channel}.csv").open("w", encoding="utf-8", newline="")
            self.handles[channel] = handle
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            self.writers[channel] = writer

    def emit(self, channel, record):
        self.writers[channel].writerow(record)
        if channel == "equity":
            self.equity.append(dict(record))
        elif channel == 'funding':
            self.funding.append(dict(record))
        elif channel == "decisions" and record.get("credit_spread_status"):
            self.credit_coverage[record["credit_spread_status"]] += 1
        elif channel == "orders":
            if record["status"] == "filled":
                self.totals["filled_orders"] += 1
                for target, source in (("fees_usd", "fees"), ("slippage_usd", "slippage_cost"),
                                       ("traded_notional_usd", "notional")):
                    self.totals[target] += record[source]
            else:
                self.totals["rejected_orders"] += 1
        elif channel == "actions":
            self.totals["gross_dividends_usd"] += record.get("gross_dividend", 0)
            self.totals["withholding_usd"] += record.get("withholding", 0)

    def close(self):
        for handle in self.handles.values():
            handle.close()


def summary_markdown(path, manifest, metrics=None):
    config = manifest["configuration"]
    lines = [f"# {config.get('strategy', 'momentum').replace('_', ' ').title()} research backtest", "", f"Status: **{manifest['status'].upper()}**", "",
             f"Snapshot: `{manifest['source_run_id']}`", "",
             f"Allocation: `{config['allocation']}`", "",
             f"Universe: `{config.get('universe', 'all')}`", "", f"Strategy: `{config.get('strategy', 'momentum')}`", ""]
    if config.get("selection") == "low_variance":
        lines.extend([f"Selection: lowest estimated variance from the top {config['selection_pool_size']} "
                      f"eligible ranks, up to {config['holdings']} holdings.", ""])
    lines.extend([f"Cost scenario: `{manifest.get('cost_scenario', 'standard')}`", ""])
    if manifest.get("fred_snapshot"):
        lines.extend([f"Macro filter: `{config.get('macro_regime', 'off')}` · FRED snapshot: `{manifest['fred_snapshot']}`",
                      "", f"Cash policy: `{config.get('cash_policy', 'off')}`",
                      "", "See [decisions.csv](decisions.csv) for the macro inputs and cash targets used at each decision.", ""])
    if coverage := manifest.get("credit_spread_coverage"):
        active = coverage.get("ready", 0)
        lines.extend([f"Credit spread was usable at {active} of {sum(coverage.values())} rebalance decisions. "
                      "Decisions without full credit coverage used the yield-curve cash target.", ""])
    if manifest.get('execution_model')=='close_to_open':
        lines.extend(['**Idealized closing-price sizing:** buy at the regular close, sell at the next open; whole shares and same-day cash reuse.',''])
    if preview := manifest.get("next_rebalance"):
        lines.extend(["## Next rebalance", ""])
        if preview["status"] == "ready":
            execution = preview["execution_date"] or "the next session"
            lines.extend([f"Decision at the {preview['decision_date']} close. Intended execution at {execution} open.",
                          f"Simulated equity USD {Decimal(preview['decision_equity']):,.2f}. "
                          f"Cash target {preview['cash_target']:.1%}."])
            if preview.get("credit_spread_status") == "ready":
                lines.append(f"Credit spread {preview['credit_spread']:.2f} pp "
                             f"(cutoffs {preview['credit_spread_lower_cutoff']:.2f} and "
                             f"{preview['credit_spread_upper_cutoff']:.2f} pp). "
                             f"Credit cash target {preview['credit_spread_cash_target']:.1%}. "
                             f"Yield-curve cash target {preview['yield_curve_cash_target']:.1%}.")
            elif preview.get("credit_spread_status"):
                lines.append(f"Credit overlay unavailable ({preview['credit_spread_status'].replace('_', ' ')}). "
                             "The target uses the yield curve.")
            lines.extend(["", "Share changes are measured against simulated holdings at the decision close. "
                          "The plan assumes closing prices and is shown before any opening fills or corporate actions.",
                          "", "| Rank | Symbol | Action | Held shares | Target shares | Share change | Close USD |",
                          "| ---: | --- | --- | ---: | ---: | ---: | ---: |"])
            for row in preview["positions"]:
                change = Decimal(row["share_change"])
                target = Decimal(row["target_shares"])
                action = "Buy" if change > 0 else ("Sell" if change < 0 else "Hold")
                if target == 0:
                    action = "Exit" if change < 0 else "No order"
                close = Decimal(row["decision_close"]) if row["decision_close"] is not None else None
                lines.append(f"| {row['rank'] or ''} | {row['ticker']} | {action} | "
                             f"{Decimal(row['shares_held']):f} | {target:f} | {change:+f} | "
                             f"{format(close, ',.3f') if close is not None else ''} |")
            lines.append("")
        elif preview["status"] == "waiting_for_month_end":
            lines.extend([f"The last available close in this run was {preview['last_session']}. "
                          "The next monthly allocation is calculated after the month-end close.", ""])
        else:
            lines.extend([f"Preview unavailable for {preview['decision_date']}. {preview['reason']}", ""])
    if metrics:
        lines.extend(["| Metric | Strategy, estimated after costs | Benchmark, gross total return |",
                      "| --- | ---: | ---: |"])
        for key in (() if config.get('sizing_mode')=='fixed_notional' else ("total_return", "cagr", "annualized_volatility", "max_drawdown")):
            strategy = metrics["strategy_estimated_after_costs"][key]
            benchmark = metrics["benchmark_gross_total_return"][key]
            lines.append(f"| {key} | {strategy:.2%} | {benchmark:.2%} |")
        if config.get('sizing_mode')=='fixed_notional':
            from shiny_alpha.reporting.sizing import entry_budget, fixed_budget_description
            fixed=metrics['fixed_notional']
            lines.extend(['', '## Fixed-notional results', '',
                f"Fee-inclusive whole-share budget per entry: USD {entry_budget(fixed):,.2f}.",
                f"Net trading P&L: USD {fixed['net_pnl_usd']:,.2f}.",
                f"External deposits: USD {fixed['external_deposits_usd']:,.2f}; withdrawals: USD {fixed['external_withdrawals_usd']:,.2f}.",
                fixed_budget_description(manifest.get("execution_model")),
                "Trading P&L excludes funding transfers."])
        lines.extend(["", "## Trading totals", "", "```json", json.dumps(metrics["trading"], indent=2), "```", ""])
    if manifest.get("error"):
        lines.extend(["## Run stopped", "", manifest["error"], "",
                      "The CSV ledgers are partial diagnostics. No complete-period performance was published.", ""])
    if manifest.get("accounting"):
        audit = manifest["accounting"]
        lines.extend(["## Independent accounting", "", f"Daily replay: **{audit['status']}** ({audit['sessions_checked']} sessions).",
                      "", f"[Accounting report]({audit['report']})", ""])
    if manifest.get("configuration_warnings"):
        lines.extend(["## Configuration diagnostics", "", *["- " + note for note in manifest["configuration_warnings"]], ""])
    if manifest.get("failure"):
        lines.extend(["## Failure diagnostics", "", "```json", json.dumps(manifest["failure"], indent=2), "```", ""])
    lines.extend(["## Assumptions and limits", "", *[f"- {item}" for item in manifest["assumptions"]], "",
                  "## Files", "", *[f"- [{name}.csv]({name}.csv)" for name in HEADERS], ""])
    path.write_text("\n".join(lines), encoding="utf-8")

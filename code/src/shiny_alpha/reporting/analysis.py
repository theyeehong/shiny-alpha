"""Read and reconcile saved backtests without a database, provider or credentials."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from hashlib import file_digest
import csv
import json
import math
from pathlib import Path

from shiny_alpha.research.metrics import performance


INPUTS = ("manifest.json", "metrics.json", "equity.csv", "orders.csv", "actions.csv",
          "targets.csv", "decisions.csv", "holdings.csv")


def file_hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _component(value):
    if not value or value in {".", ".."} or any(char in value for char in '/\\:'):
        raise ValueError("Snapshot and experiment IDs must be single directory names.")
    return value


def select_backtest(paths, snapshot, run="latest"):
    folder = paths.data / "experiments/backtests" / _component(snapshot)
    if run != "latest":
        result = folder / _component(run)
        if not (result / "manifest.json").is_file():
            raise ValueError(f"No saved backtest manifest for experiment {run}.")
        return result
    complete = []
    for manifest_path in folder.glob("*/manifest.json"):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("status") == "complete":
            complete.append((manifest.get("completed_at", manifest.get("created_at", "")),
                             manifest_path.parent.name, manifest_path.parent))
    if not complete:
        raise ValueError("No completed backtest found. Failed/in-progress ledgers cannot produce a performance report.")
    return max(complete)[2]


def _close(actual, expected, label):
    if not math.isclose(float(actual), float(expected), rel_tol=1e-8, abs_tol=1e-6):
        raise ValueError(f"Saved backtest does not reconcile: {label} ({actual} versus {expected}).")


def _csv(folder, name, required, numbers=()):
    with (folder / name).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not set(required) <= set(reader.fieldnames or ()):
            raise ValueError(f"Missing report fields in {name}.")
        rows = list(reader)
    for row in rows:
        for field in numbers:
            value = float(row.get(field) or 0)
            if not math.isfinite(value):
                raise ValueError(f"Nonfinite {field} in {name}.")
            row[field] = value
        for field in ("date", "decision_date", "execution_date", "event_date"):
            if row.get(field):
                row[field] = date.fromisoformat(row[field])
    return rows


def _return(end, start):
    return end / start - 1 if start > 0 else None


@dataclass
class BacktestReportData:
    folder: Path
    manifest: dict
    metrics: dict
    equity: list
    orders: list
    actions: list
    targets: list
    decisions: list
    holdings: list
    monthly: dict
    annual: dict
    drawdowns: dict
    diagnostics: dict
    hashes: dict
    price_returns: object | None = None
    price_returns_error: str | None = None
    funding: list | None = None


def load_backtest_report(folder):
    folder = Path(folder).expanduser().resolve()
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "complete":
        raise ValueError("PDF performance reports require a completed run; partial ledgers are diagnostics only.")
    if any(not (folder / name).is_file() for name in INPUTS):
        raise ValueError("Completed backtest is missing a required manifest, metrics or CSV ledger.")
    hashes = {name: file_hash(folder / name) for name in INPUTS}
    metrics = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
    equity = _csv(folder, "equity.csv", ("date", "cash", "positions_value", "equity", "benchmark_equity", "positions"),
                  ("cash", "positions_value", "equity", "benchmark_equity", "positions"))
    orders = _csv(folder, "orders.csv", ("date", "ticker", "status", "side", "quantity", "fees", "notional", "slippage_cost"),
                  ("quantity", "fees", "notional", "slippage_cost"))
    actions = _csv(folder, "actions.csv", ("date", "action", "gross_dividend", "withholding"),
                   ("gross_dividend", "withholding"))
    targets = _csv(folder, "targets.csv", ("decision_date", "ticker", "target_quantity"), ("target_quantity",))
    decisions = _csv(folder, "decisions.csv", ("decision_date", "selected_count", "eligible_count"),
                     ("selected_count", "eligible_count"))
    holdings = _csv(folder, "holdings.csv", ("date", "ticker", "quantity", "market_value"), ("quantity", "market_value"))
    initial = float(manifest["configuration"]["initial_capital"])
    if not math.isfinite(initial) or initial <= 0 or len(equity) < 2:
        raise ValueError("Report requires positive initial capital and at least two equity observations.")
    dates = [row["date"] for row in equity]
    if dates != sorted(set(dates)):
        raise ValueError("Equity observations must be unique and ordered by date.")
    for row in equity:
        if min(row[field] for field in ("cash", "positions_value", "equity", "benchmark_equity", "positions")) < 0:
            raise ValueError("Cash-funded long-only report contains negative portfolio values.")
        _close(row["cash"] + row["positions_value"], row["equity"], "cash plus positions")
    fixed=manifest['configuration'].get('sizing_mode')=='fixed_notional'
    per_position = manifest.get("execution_model", "close_to_open") == "next_open"
    funding=[]
    if fixed:
        from shiny_alpha.research.fixed_notional import fixed_performance
        funding=_csv(folder,'funding.csv',('date','session','amount','cash_after','reason'),('amount','cash_after'))
        hashes['funding.csv']=file_hash(folder/'funding.csv')
        budget = manifest["configuration"]["entry_budget" if per_position else "daily_budget"]
        recomputed = fixed_performance(equity, initial, budget, funding, per_position=per_position)
        for key,value in recomputed['fixed_notional'].items():_close(value,metrics['fixed_notional'][key],key)
    else:
        recomputed = performance(equity, initial)
    for series in ("strategy_estimated_after_costs", "benchmark_gross_total_return"):
        for key, value in recomputed[series].items():
            if value is None:
                if metrics[series][key] is not None:
                    raise ValueError(f"Saved backtest does not reconcile: {key}.")
            else:
                _close(value, metrics[series][key], key)
    for key in ("sessions", "start", "end"):
        if recomputed[key] != metrics[key]:
            raise ValueError(f"Saved backtest does not reconcile: {key}.")
    fills = [row for row in orders if row["status"] == "filled"]
    rejected = [row for row in orders if row["status"] == "rejected"]
    if len(fills) + len(rejected) != len(orders):
        raise ValueError("Unknown order status in saved ledger.")
    if any(row["side"] not in {"buy", "sell"} or min(row[field] for field in
           ("quantity", "fees", "notional", "slippage_cost")) < 0 for row in fills):
        raise ValueError("Invalid filled-order side or amount.")
    trading = {"filled_orders": len(fills), "rejected_orders": len(rejected),
               "fees_usd": sum(row["fees"] for row in fills),
               "slippage_usd": sum(row["slippage_cost"] for row in fills),
               "traded_notional_usd": sum(row["notional"] for row in fills),
               "gross_dividends_usd": sum(row["gross_dividend"] for row in actions),
               "withholding_usd": sum(row["withholding"] for row in actions)}
    for key, value in trading.items():
        _close(value, metrics["trading"][key], key)
    end_holdings = [row for row in holdings if row["date"] == dates[-1]]
    _close(sum(row["market_value"] for row in end_holdings), equity[-1]["positions_value"], "final holdings")
    _close(len(end_holdings), equity[-1]["positions"], "final holding count")
    annual, monthly = {}, {}
    previous = {"equity": initial, "benchmark_equity": initial}
    period_starts = {}
    peaks = dict(previous)
    drawdowns = {field: [] for field in previous}
    for row in equity:
        year, month = row["date"].year, row["date"].month
        for period in (year, (year, month)):
            if period not in period_starts:
                period_starts[period] = dict(previous)
            result = {field: _return(row[field], period_starts[period][field]) for field in previous}
            (annual if isinstance(period, int) else monthly)[period] = result
        for field in previous:
            peaks[field] = max(peaks[field], row[field])
            drawdowns[field].append(row[field] / peaks[field] - 1)
            previous[field] = row[field]
    fees_by_year, fills_by_year, fee_components = defaultdict(float), Counter(), defaultdict(float)
    for row in fills:
        fees_by_year[row["date"].year] += row["fees"]
        fills_by_year[row["date"].year] += 1
        components = {key[4:]: float(value or 0) for key, value in row.items() if key.startswith("fee_")}
        if any(not math.isfinite(value) or value < 0 for value in components.values()):
            raise ValueError("Invalid fee component in orders.csv.")
        for key, value in components.items():
            fee_components[key] += value
    component_total = sum(fee_components.values())
    if component_total > trading["fees_usd"] + 1e-6:
        raise ValueError("Fee components exceed recorded total fees.")
    if trading["fees_usd"] - component_total > 1e-6:
        fee_components["unattributed"] = trading["fees_usd"] - component_total
    trailing_cash = []
    for row in reversed(equity):
        if row["positions"] != 0 or abs(row["positions_value"]) > 1e-8:
            break
        trailing_cash.append(row["date"])
    exposures = [row["positions_value"] / row["equity"] if row["equity"] > 0 else 0 for row in equity]
    final_decision = max((row["decision_date"] for row in decisions), default=None)
    last_targets = [row for row in targets if row["decision_date"] == final_decision]
    diagnostics = {"initial_capital": initial, "final_cash": equity[-1]["cash"],
        "average_invested_fraction": sum(exposures) / len(exposures), "exposures": exposures,
        "cash_only_sessions": sum(row["positions"] == 0 for row in equity),
        "trailing_cash_sessions": len(trailing_cash),
        "cash_only_since": min(trailing_cash) if trailing_cash else None,
        "last_fill": max((row["date"] for row in fills), default=None),
        "zero_targets": sum(row["target_quantity"] == 0 for row in targets),
        "target_count": len(targets), "last_target_count": len(last_targets),
        "last_zero_targets": sum(row["target_quantity"] == 0 for row in last_targets),
        "final_decision": final_decision, "fees_by_year": dict(fees_by_year),
        "fills_by_year": dict(fills_by_year), "fee_components": dict(fee_components),
        "rejections": dict(Counter(row.get("reason", "unspecified") for row in rejected)),
        "action_counts": dict(Counter(row["action"] for row in actions)), "final_holdings": end_holdings}
    result=BacktestReportData(folder, manifest, metrics, equity, orders, actions, targets, decisions,
                              holdings, monthly, annual, drawdowns, diagnostics, hashes)
    result.funding=funding
    if fixed:
        from shiny_alpha.research.fixed_notional import pnl_points
        result.monthly={}
        result.annual={}
        for row in pnl_points(result):
            day=row['date']
            for target,key in ((result.monthly,(day.year,day.month)),(result.annual,day.year)):
                values=target.setdefault(key,{'equity':0,'benchmark_equity':None})
                values['equity'] += row["daily_pnl"] if per_position else row["daily_pnl"] / budget
    if manifest.get('execution_model')=='close_to_open':
        from shiny_alpha.reporting.price_returns import load_price_calendar,FILES
        try:
            result.price_returns=load_price_calendar(folder)
            if result.price_returns is not None:
                hashes.update({name:file_hash(folder/name) for name in FILES})
        except (ValueError,OSError,KeyError) as error:
            result.price_returns_error=str(error)
    return result

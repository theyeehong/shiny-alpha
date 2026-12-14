"""Link and compare independent momentum lookbacks using saved results."""

from collections import defaultdict
from datetime import timedelta
import json

from shiny_alpha.data.ingestion import write_json
from shiny_alpha.reporting.analysis import _component, load_backtest_report
from shiny_alpha.research.fixed_notional import pnl_points


MOMENTUM_COMPARISON = "momentum_comparison.json"
MODE_TITLES = {
    "compound": "Compound return after costs",
    "fixed_notional": "Fixed-notional net P&L (USD)",
}


def link_momentum_runs(snapshot, runs):
    members = []
    folders = []
    for months, modes in runs.items():
        for mode, manifest in modes.items():
            data = load_backtest_report(manifest.parent)
            folders.append(data.folder)
            members.append({"months": months, "mode": mode, "run": data.folder.name, "input_sha256": data.hashes})
    link = {"schema_version": 1, "snapshot": snapshot, "members": members}
    for folder in folders:
        write_json(folder / MOMENTUM_COMPARISON, link)


def load_momentum_comparison(data):
    path = data.folder / MOMENTUM_COMPARISON
    if not path.is_file():
        return []
    link = json.loads(path.read_text(encoding="utf-8"))
    members = link["members"]
    runs = {member["run"] for member in members}
    if (link["schema_version"] != 1 or link["snapshot"] != data.manifest["source_run_id"]
            or data.folder.name not in runs or len(runs) != len(members)
            or len({(member["months"], member["mode"]) for member in members}) != len(members)
            or len({member["months"] for member in members}) < 2):
        raise ValueError("Invalid momentum comparison link.")
    result = []
    parent = data.folder.parent
    for member in members:
        folder = parent / _component(member["run"])
        if not folder.resolve().is_relative_to(parent.resolve()):
            raise ValueError("Momentum comparison escaped its snapshot folder.")
        report = data if folder == data.folder else load_backtest_report(folder)
        cfg = report.manifest["configuration"]
        if (cfg["strategy"] != "momentum" or cfg["lookback_months"] != member["months"]
                or cfg["sizing_mode"] != member["mode"] or cfg["sizing_mode"] not in MODE_TITLES
                or cfg["universe"] != data.manifest["configuration"]["universe"]
                or report.manifest["source_run_id"] != link["snapshot"]
                or report.manifest["normalized_manifest_sha256"] != data.manifest["normalized_manifest_sha256"]
                or any(report.metrics[key] != data.metrics[key] for key in ("start", "end", "sessions"))
                or report.hashes != member["input_sha256"]):
            raise ValueError("Momentum comparison inputs changed or do not match their linked runs.")
        result.append(report)
    return result


def comparison_series(reports):
    """Group curves by sizing. Fixed-notional P&L excludes external funding."""
    series = defaultdict(dict)
    for report in reports:
        config = report.manifest["configuration"]
        mode = config["sizing_mode"]
        if mode == "compound":
            capital = config["initial_capital"]
            points = [(row["date"], row["equity"] / capital - 1) for row in report.equity]
        else:
            points = [(row["date"], row["cumulative_pnl"]) for row in pnl_points(report)]
        points.insert(0, (points[0][0] - timedelta(days=1), 0.0))
        series[mode][config["lookback_months"]] = points
    return series

"""Saved-run discovery and chart inputs shared by the UI and tests."""

from dataclasses import dataclass
from datetime import timedelta
import json

from shiny_alpha.reporting.analysis import INPUTS


@dataclass(frozen=True)
class SavedRun:
    key: str
    snapshot: str
    run: str
    folder: object
    manifest: dict

    @property
    def label(self):
        from shiny_alpha.research.experiments import read_annotations
        annotation = read_annotations(self.folder)
        name = annotation.get("name", "")
        config = self.manifest.get("configuration", {})
        variant = (f" | {config['lookback_months']}m | {config.get('sizing_mode', 'compound').replace('_', ' ')}"
                   if config.get("strategy") == "momentum" and "lookback_months" in config else "")
        return ((name + " | " if name else "") + f"{config.get('allocation', 'unknown').replace('_', ' ')} | {config.get('universe', 'all')} | "
                f"{config.get('strategy', 'momentum')}{variant} | {self.run[-8:]} | {self.manifest.get('status', 'unknown')}")


def index_runs(paths):
    base = (paths.data / "experiments/backtests").resolve()
    runs, errors = [], []
    for path in base.glob("*/*/manifest.json"):
        if not path.resolve().is_relative_to(base):
            continue
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            errors.append(str(path.parent.relative_to(base)))
            continue
        snapshot, run = path.parent.parent.name, path.parent.name
        runs.append(SavedRun(f"{snapshot}/{run}", snapshot, run, path.parent, manifest))
    runs.sort(key=lambda item: (item.manifest.get("completed_at", item.manifest.get("created_at", "")), item.key), reverse=True)
    return runs, errors


def input_signature(folder):
    from shiny_alpha.reporting.price_returns import FILES
    names=(*INPUTS,*(name for name in (*FILES,'funding.csv','sizing_comparison.json') if (folder/name).is_file()))
    return tuple((name, (folder / name).stat().st_size, (folder / name).stat().st_mtime_ns) for name in names)


def equity_points(data, start=None, end=None, anchor=False):
    rows = [dict(row) for row in data.equity
            if (start is None or row["date"] >= start) and (end is None or row["date"] <= end)]
    if anchor and rows and rows[0]["date"] == data.equity[0]["date"]:
        initial = data.diagnostics["initial_capital"]
        rows.insert(0, {"date": rows[0]["date"] - timedelta(days=1), "equity": initial,
            "benchmark_equity": initial, "cash": initial, "positions_value": 0, "positions": 0})
    return rows

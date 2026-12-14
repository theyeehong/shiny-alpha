"""Names/tags/notes and comparisons without mutating primary run provenance."""

import json
import re

from shiny_alpha.core.locking import exclusive_lock
from shiny_alpha.data.ingestion import utc_now, write_json
from shiny_alpha.reporting.analysis import load_backtest_report


def read_annotations(folder):
    file = folder / "annotations.json"
    if not file.exists():
        return {}
    return json.loads(file.read_text(encoding="utf-8"))


def annotate_run(folder, *, name=None, tags=None, notes=None):
    if name is not None and (not name.strip() or len(name) > 200):
        raise ValueError("Experiment name must contain 1..200 characters.")
    if tags is not None and (len(tags) > 20 or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", tag) for tag in tags)):
        raise ValueError("Use at most 20 tags of 1..40 letters, numbers, underscores or hyphens.")
    if notes is not None and len(notes) > 10000:
        raise ValueError("Experiment notes must not exceed 10000 characters.")
    with exclusive_lock(folder / ".annotations.lock"):
        result = read_annotations(folder)
        result.update({key: value for key, value in (("name", name), ("tags", tags), ("notes", notes)) if value is not None})
        result["updated_at"] = utc_now()
        write_json(folder / "annotations.json", result)
    return folder / "annotations.json"


def list_experiments(paths, *, snapshot=None, tag=None, status=None):
    from shiny_alpha.dashboard.data import index_runs
    runs, errors = index_runs(paths)
    records = []
    for run in runs:
        if snapshot and run.snapshot != snapshot or status and run.manifest.get("status") != status:
            continue
        annotations = read_annotations(run.folder)
        if tag and tag not in annotations.get("tags", []):
            continue
        cfg = run.manifest.get("configuration", {})
        records.append({"snapshot": run.snapshot, "run": run.run, "status": run.manifest.get("status"),
                        "name": annotations.get("name", ""), "tags": annotations.get("tags", []),
                        "universe": cfg.get("universe", "all"), "strategy": cfg.get("strategy", "momentum"),
                        "allocation": cfg.get("allocation"), "cost_scenario": run.manifest.get("cost_scenario", "standard"),
                        "accounting": run.manifest.get("accounting", {}).get("status", "not_recorded")})
    return {"runs": records, "unreadable_manifests": errors}


def compare_runs(folders):
    if len(folders) < 2:
        raise ValueError("Select at least two completed runs to compare.")
    reports = [load_backtest_report(folder) for folder in folders]
    settings, rows = [], []
    for report in reports:
        cfg = {"universe": "all", "strategy": "momentum", **report.manifest["configuration"],
               "cost_scenario": report.manifest.get("cost_scenario", "standard")}
        settings.append(cfg)
        result = report.metrics["strategy_estimated_after_costs"]
        rows.append({"run": report.folder.name, "name": read_annotations(report.folder).get("name", ""),
                     "start": report.metrics["start"], "end": report.metrics["end"],
                     "final_equity": result["final_equity"], "total_return": result["total_return"],
                     "sizing_mode":cfg.get('sizing_mode','compound'),
                     "net_pnl_usd":report.metrics.get('fixed_notional',{}).get('net_pnl_usd',result['final_equity']-cfg['initial_capital']),
                     "fees": report.metrics["trading"]["fees_usd"], "cash_only_sessions": report.diagnostics["cash_only_sessions"]})
    differences = {key: [cfg.get(key) for cfg in settings] for key in sorted(set().union(*settings))
                   if any(cfg.get(key) != settings[0].get(key) for cfg in settings[1:])}
    code = [report.manifest.get("runtime", {}).get("code_sha256") for report in reports]
    inputs = [report.manifest.get("normalized_manifest_sha256") for report in reports]
    fees = [report.manifest.get("fee_profile_sha256") for report in reports]
    return {"runs": rows, "configuration_differences": differences,
            "code_hashes": code, "input_manifest_hashes": inputs, "fee_profile_hashes": fees,
            "same_recorded_code": len(set(code)) == 1 if all(code) else None,
            "same_recorded_inputs": len(set(inputs)) == 1 if all(inputs) else None,
            "same_recorded_fee_profile": len(set(fees)) == 1 if all(fees) else None,
            "note": "Saved full-period comparison, not a common-date performance ranking. Multiple differences can confound interpretation; missing legacy provenance is reported as unknown."}

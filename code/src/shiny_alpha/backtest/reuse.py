"""Reuse completed equity portfolios when their simulation inputs still match."""

import csv
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from time import perf_counter

from shiny_alpha.core.observability import runtime_provenance
from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.data.normalization import latest_normalization
from shiny_alpha.execution.otc_notices import load_otc_notices
from shiny_alpha.reporting.analysis import _component, load_backtest_report
from shiny_alpha.research.readiness import check_files
from shiny_alpha.strategies.registry import strategy_definition
from shiny_alpha.universe.selection import universe_definition


# Prior release hashes for the orchestration files changed to add --resume.
# All other source files still have to reproduce the original full code hash.
_PRIOR_CONTROL_FILES = {
    "src/shiny_alpha/interfaces/cli.py": "486cd41079dc5ffc633d1528178df7617471bb75732ae5fc125db4e12ebb6c36",
    "src/shiny_alpha/backtest/sizing.py": "af05566887becc42fe270092fe1e077651fae167aaa98778176faeb0c24e5394",
}


def _prior_code_hash(code):
    files = sorted((code / "src").rglob("*.py"))
    if (code / "pyproject.toml").is_file():
        files.append(code / "pyproject.toml")
    digest = hashlib.sha256()
    for file in files:
        relative = file.relative_to(code).as_posix()
        if relative == "src/shiny_alpha/backtest/reuse.py":
            continue
        value = _PRIOR_CONTROL_FILES.get(relative) or checksum(file)
        digest.update(relative.encode() + b"\0" + value.encode() + b"\n")
    return digest.hexdigest()


def _hash_or_none(path):
    return checksum(path) if path.is_file() else None


def _notice_records(file):
    return {item.security_id: item.provenance() for item in load_otc_notices(file).values()}


def _untouched_by_added_notices(folder, saved, current):
    original = {row["security_id"]: row for row in saved}
    if len(original) != len(saved) or any(current.get(key) != row for key, row in original.items()):
        return False
    added = {key: row for key, row in current.items() if key not in original}
    if not added:
        return True
    for name in ("orders", "targets", "holdings"):
        with (folder / f"{name}.csv").open(encoding="utf-8", newline="") as stream:
            records = csv.DictReader(stream)
            date_field = "execution_date" if name == "targets" else "date"
            if not {"security_id", date_field} <= set(records.fieldnames or ()):
                return False
            for row in records:
                notice = added.get(row["security_id"])
                if notice is None:
                    continue
                publication = notice["published_at"][:10]
                day = row[date_field]
                if (not day or day > publication or (day == publication
                        and (name == "holdings" or notice.get("allow_same_day_open")))):
                    return False
    return True


class SavedPortfolios:
    def __init__(self, paths, snapshot, *, command_line=None, cost_scenario="standard", run_metadata=None,
                 fred_snapshot=None):
        from shiny_alpha.backtest.run import matching_research_check

        self.paths, self.snapshot = paths, _component(snapshot)
        self.root = paths.data / "experiments/backtests" / self.snapshot
        self.command_line, self.cost_scenario, self.run_metadata = command_line, cost_scenario, run_metadata
        self.fred_snapshot = fred_snapshot
        self.normalized_path, self.normalized = latest_normalization(paths, snapshot)
        self.normalized_hash = checksum(self.normalized_path)
        check, _ = matching_research_check(paths, snapshot, self.normalized_path, self.normalized)
        self.research_hash = checksum(check)
        self.code_hashes = {runtime_provenance(paths)["code_sha256"], _prior_code_hash(paths.code)}
        data_config = paths.code / "configs/data"
        self.review_hashes = {
            key: _hash_or_none(data_config / f"{key}.toml") for key in ("action_reviews", "settlement_reviews")
        }
        self.review_hashes["fx_reference"] = _hash_or_none(paths.data / "reference/fx_usd.csv")
        notice_file = data_config / "otc_notices.toml"
        self.notice_hash = _hash_or_none(notice_file)
        self.notices = _notice_records(notice_file)
        self._checked_tables = set()
        self._candidates = []
        for path in sorted(self.root.glob("*/manifest.json"), reverse=True):
            if path.parent.resolve().parent != self.root.resolve():
                continue
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if saved.get("status") == "complete" and not saved.get("reused_from"):
                self._candidates.append((path.parent, saved))

    def _matches(self, folder, saved, config):
        effective = replace(config, slippage_bps=0) if self.cost_scenario == "no_trading_costs" else config
        required = ({"stocks", "funds", "tickers", "actions"} | strategy_definition(config.strategy).required_tables
                    | universe_definition(config.universe).required_tables)
        fee = self.paths.code / config.fee_config
        if config.uses_fred:
            from shiny_alpha.data.macro_snapshot import resolve_macro_snapshot
            source = resolve_macro_snapshot(self.paths, self.fred_snapshot)
            if saved.get("fred_snapshot") != source.snapshot or saved.get("macro_inputs") != source.provenance(self.paths):
                return False
        override_hash = _hash_or_none(self.paths.code / config.outcome_overrides) if config.outcome_overrides else None
        if (saved["source_run_id"] != self.snapshot
                or saved["normalized_manifest_sha256"] != self.normalized_hash
                or saved["research_check_sha256"] != self.research_hash
                or saved["configuration"] != json.loads(json.dumps(effective.to_dict()))
                or saved["requested_slippage_bps"] != config.slippage_bps
                or saved["cost_scenario"] != self.cost_scenario
                or saved["runtime"]["code_sha256"] not in self.code_hashes
                or saved["accounting"]["status"] != "passed"
                or not saved["input_integrity"]["sha256_verified"]
                or set(saved["input_tables"]) != required
                or saved["fee_profile_sha256"] != checksum(fee)
                or saved.get("outcome_overrides_sha256") != override_hash
                or any(saved[key]["sha256"] != sha for key, sha in self.review_hashes.items())):
            return False
        if self.normalized.get("provider") == "sharadar_direct":
            previous = saved["otc_notices"]
            return previous["sha256"] == self.notice_hash or _untouched_by_added_notices(
                folder, previous["records"], self.notices,
            )
        return True

    def take(self, config, label, emit):
        for folder, saved in self._candidates:
            try:
                if not self._matches(folder, saved, config):
                    continue
                report = load_backtest_report(folder)
            except (KeyError, OSError, TypeError, ValueError):
                continue
            tables = set(saved["input_tables"]) - self._checked_tables
            if tables:
                check_files(self.normalized_path.parent,
                            {"tables": {name: self.normalized["tables"][name] for name in tables}}, True)
                self._checked_tables.update(tables)
            file = self._publish(report)
            emit(f"Reusing {label} from {folder.name}")
            return file
        return None

    def _publish(self, report):
        started = perf_counter()
        folder = self.root / new_run_id()
        saved = dict(report.manifest)
        saved["reused_from"] = {
            "run": report.folder.name, "input_sha256": report.hashes,
            "original_completed_at": saved["completed_at"], "validated_otc_notices_sha256": self.notice_hash,
        }
        saved["created_at"] = saved["completed_at"] = utc_now()
        if self.command_line is not None:
            saved["command_line"] = self.command_line
        saved["assumptions"] = [
            *saved["assumptions"],
            "Portfolio and diagnostic ledgers were reused from the run identified in reused_from. Later notice additions were checked against saved targets, orders and holdings.",
        ]
        with tempfile.TemporaryDirectory(prefix=".reuse-", dir=self.root) as temp:
            stage = Path(temp) / "run"
            stage.mkdir()
            for name, expected in report.hashes.items():
                if name != "manifest.json":
                    shutil.copyfile(report.folder / name, stage / name)
                    if checksum(stage / name) != expected:
                        raise ValueError("Saved portfolio inputs changed while copying the run.")
            audit = Path(saved["accounting"]["report"])
            if audit.is_absolute() or ".." in audit.parts:
                raise ValueError("Saved portfolio audit path escaped its run directory.")
            for name in (Path("report.md"), Path("preflight.json"), audit):
                source = (report.folder / name).resolve()
                if not source.is_relative_to(report.folder):
                    raise ValueError("Saved portfolio diagnostic escaped its run directory.")
                if source.is_file():
                    (stage / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, stage / name)
            if self.run_metadata:
                from shiny_alpha.research.experiments import annotate_run
                annotate_run(stage, **self.run_metadata)
            elapsed = perf_counter() - started
            saved["profile"] = {"elapsed_seconds": elapsed, "stages": [
                {"stage": "reuse_completed_portfolio", "seconds": elapsed, "status": "complete"},
            ]}
            write_json(stage / "manifest.json", saved)
            write_json(stage / "profile.json", saved["profile"])
            stage.rename(folder)
        return folder / "manifest.json"

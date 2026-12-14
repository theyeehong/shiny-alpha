"""One-command acquisition -> processing -> full-history preflight -> publication."""

from dataclasses import asdict
import json
import os
from pathlib import Path
import re
from stat import S_IMODE
from tempfile import NamedTemporaryFile

from shiny_alpha.core.config import DownloadSettings, load_env
from shiny_alpha.core.locking import exclusive_lock
from shiny_alpha.core.observability import RunProfiler, runtime_provenance, failure_diagnostic
from shiny_alpha.core.settings import ProcessingSettings
from shiny_alpha.data.ingestion import download_snapshot, new_run_id, utc_now, write_json, checksum
from shiny_alpha.data.pipeline import process_snapshot, publish_snapshot
from shiny_alpha.data.storage.engine import duckdb_module, processing_config
from shiny_alpha.data.validation import read_manifest


REQUIRED_DATA_TABLES = frozenset({"descriptions", "tickers", "actions", "stocks", "fundamentals",
                                  "daily", "events", "sp500", "funds", "metrics"})


_TLDR_ASSIGNMENT = re.compile(
    rb"""(?m)^((?:\xef\xbb\xbf)?[ \t]*(?:export[ \t]+)?SNAPSHOT_ID[ \t]*=[ \t]*)"""
    rb"""("[A-Za-z0-9_-]*"|'[A-Za-z0-9_-]*'|[A-Za-z0-9_-]+)(?=[ \t]*(?:#[^\r\n]*)?\r?$)"""
)


def _sync_tldr_snapshot(paths):
    tldr = paths.code / "TLDR.md"
    if tldr.is_symlink():
        raise ValueError("TLDR.md must be a regular project file.")
    if not tldr.is_file():
        return {"status": "skipped", "reason": "TLDR.md is absent."}

    # Local processing also acquires this lock when publishing. Use the
    # currently published ID even if a separate publication won the race.
    with exclusive_lock(paths.data / "cache/locks/publication.lock"):
        pointer = paths.data / "catalog/current.json"
        snapshot = json.loads(pointer.read_text(encoding="utf-8")).get("snapshot")
        if not isinstance(snapshot, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", snapshot):
            raise ValueError("Invalid published Sharadar snapshot ID.")
        value = snapshot.encode("ascii")
        original = tldr.read_bytes()

        def substitute(match):
            old = match[2]
            quote = old[:1] if old[:1] in {b'"', b"'"} else b""
            return match[1] + quote + value + quote

        updated, assignments = _TLDR_ASSIGNMENT.subn(substitute, original)
        if not assignments:
            return {"status": "skipped", "reason": "No literal SNAPSHOT_ID assignment in TLDR.md."}
        if updated == original:
            return {"status": "unchanged", "snapshot": snapshot, "assignments": assignments}

        temporary = None
        try:
            with NamedTemporaryFile(dir=tldr.parent, prefix=".TLDR-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(updated)
            temporary.chmod(S_IMODE(tldr.stat().st_mode))
            if tldr.read_bytes() != original:
                raise RuntimeError("TLDR.md changed during snapshot sync.")
            temporary.replace(tldr)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return {"status": "updated", "snapshot": snapshot, "assignments": assignments}


class PipelineConfigurationError(ValueError):
    """An internally generated, credential-free prerequisite message."""


def require_bundle(tables):
    missing = REQUIRED_DATA_TABLES - set(tables)
    if missing:
        raise PipelineConfigurationError("The full data pipeline requires these missing tables: " + ", ".join(sorted(missing)))


def data_pipeline(paths, *, resume=None, snapshot=None, download_config=None, memory_limit=None,
                  threads=None, benchmark=None, publish=None, strict=None, emit=print,
                  keep_snapshots=None, settings=None, client=None):
    """No credentials are loaded when processing an existing complete snapshot.

    resume is a data-pipeline workflow ID. Snapshot and processing IDs are
    captured before expensive work so interrupted downloads/processes resume
    their own checkpoints. Download failures never serialize upstream messages.
    """
    if resume and snapshot:
        raise ValueError("Choose --resume or --snapshot.")
    duckdb_module()  # Missing dependencies/resources fail before any download.
    runtime = ProcessingSettings.load(paths)
    memory_limit = runtime.memory_limit if memory_limit is None else memory_limit
    threads = runtime.threads if threads is None else threads
    processing_config(memory_limit, threads, paths.data / "cache")
    if resume and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", resume):
        raise ValueError("Resume with the data-pipeline ID, not a path.")
    output = paths.data / "experiments/data_pipelines" / (resume or new_run_id())
    file = output / "pipeline.json"
    if resume and not file.is_file():
        raise ValueError("The requested data-pipeline run does not exist.")
    output.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(paths.data / "cache/locks/sharadar-pipeline.lock"):
        report = json.loads(file.read_text()) if resume else {
            "workflow_id": output.name, "created_at": utc_now(), "snapshot": snapshot,
            "download_requested": snapshot is None, "stages": {}}
        prior = report.get("configuration", {})
        benchmark = benchmark if benchmark is not None else prior.get("benchmark", "SPY")
        publish = publish if publish is not None else prior.get("publish", True)
        strict = strict if strict is not None else prior.get("strict", False)
        keep_snapshots = keep_snapshots if keep_snapshots is not None else prior.get("keep_snapshots", False)
        profiler = RunProfiler()
        if resume:
            report.setdefault("attempts", []).append({key:report[key] for key in
                ("status", "configuration", "stages", "completed_at", "stopped_at", "failure", "backtest_readiness", "profile") if key in report})
        for key in ("failure", "stopped_at", "completed_at", "backtest_readiness", "warnings", "normalized_manifest_sha256", "retention", "tldr_snapshot"):
            report.pop(key, None)
        report["stages"] = {}
        report.update(status="running", runtime=runtime_provenance(paths),
                      configuration={"benchmark":benchmark,"memory_limit":memory_limit,"threads":threads,
                                     "strict":strict,"publish":publish,"keep_snapshots":keep_snapshots})
        write_json(file, report)
        emit(f"Data-pipeline ID: {output.name}")
        emit(f"Resume command: shiny-alpha data-pipeline --resume {output.name}")
        def capture(message):
            if message.startswith("Snapshot: "):
                report["snapshot"] = message.removeprefix("Snapshot: ").strip()
                write_json(file, report)
            if message.startswith("Processing run: "):
                report["processing_id"] = message.removeprefix("Processing run: ").strip()
                write_json(file, report)
            emit(message)
        def stage(name, operation):
            report["current_stage"] = name
            report["stages"][name] = {"status": "running"}
            write_json(file, report)
            emit(f"Data pipeline stage: {name}")
            with profiler.stage(name):
                result = operation()
            report["stages"][name] = {"status": "complete", "result": result}
            write_json(file, report)
            return result
        try:
            def acquire():
                if report.get("snapshot"):
                    _, existing = read_manifest(paths, report["snapshot"])
                    require_bundle(existing.get("requested_tables", []))
                    if existing.get("status") == "complete":
                        return {"snapshot": report["snapshot"], "download_skipped": True}
                if not report["download_requested"]:
                    raise ValueError("The supplied --snapshot is not a completed download.")
                nonlocal settings, client
                if report.get("download_settings"):
                    values = dict(report["download_settings"])
                    values["tables"] = tuple(values["tables"])
                    settings = DownloadSettings(**values)
                elif settings is None:
                    settings = DownloadSettings.load(download_config or paths.code / "configs/data/sharadar.toml")
                require_bundle(settings.tables)
                report["download_settings"] = asdict(settings)
                write_json(file, report)
                if client is None:
                    load_env(paths.code / ".env")
                    from shiny_alpha.data.providers.sharadar import SharadarClient
                    api_key = os.getenv("SHARADAR_API_KEY", "")
                    if not api_key.strip():
                        raise PipelineConfigurationError("Configure SHARADAR_API_KEY in your local code/.env or environment, then resume this workflow.")
                    client = SharadarClient(api_key, settings)
                manifest = download_snapshot(paths, settings, client, report.get("snapshot"), emit=capture)
                report["snapshot"] = manifest.parent.name
                return {"snapshot": report["snapshot"], "download_skipped": False}
            stage("download", acquire)
            def process():
                path = process_snapshot(paths, report["snapshot"], resume=report.get("processing_id"),
                    benchmark=benchmark, memory_limit=memory_limit, threads=threads, publish=False, emit=capture)
                local = json.loads(path.read_text())
                if local["status"] != "complete":
                    raise ValueError(f"Local processing failed; inspect {paths.get_display_uri(path)}")
                warnings = []
                for name in ("audit", "research_check"):
                    checked = json.loads((paths.root/local["stages"][name]["result"]["path"]).read_text())
                    warnings.extend(f"{name}: {note}" for note in checked.get("warnings", []))
                    for table, info in checked.get("tables", {}).items():
                        warnings.extend(f"{name}/{table}: {note}" for note in info.get("warnings", []))
                return {"report": path.relative_to(paths.root).as_posix(),
                        "warnings": warnings,
                        "normalized_manifest": local["stages"]["normalization"]["result"]["path"]}
            local = stage("processing", process)
            normalized_path = (paths.root / local["normalized_manifest"]).resolve()
            if not normalized_path.is_relative_to((paths.data / "normalized").resolve()):
                raise ValueError("Processing returned an out-of-scope normalization.")
            normalized = json.loads(normalized_path.read_text())
            normalized_hash = checksum(normalized_path)
            def preflight():
                from shiny_alpha.backtest.config import BacktestConfig
                from shiny_alpha.backtest.market import CatalogMarket
                from shiny_alpha.data.storage.catalog import ResearchCatalog, catalog_path
                from shiny_alpha.execution.otc_notices import load_otc_notices
                from shiny_alpha.research.preflight import inspect_market
                with ResearchCatalog(paths, catalog_path(paths, normalized), memory_limit, threads) as catalog:
                    dates = catalog.connection.execute("SELECT date FROM funds WHERE ticker=? ORDER BY date", [benchmark]).fetchall()
                    if len(dates) < 3:
                        raise ValueError("Full-history preflight needs at least three benchmark observations.")
                    config = BacktestConfig(start=dates[1][0],end=dates[-1][0],benchmark=benchmark,
                        category_terms=(),memory_limit=memory_limit,threads=threads)
                    market = CatalogMarket(catalog,config)
                    notice_file = (paths.code / "configs/data/otc_notices.toml"
                                   if normalized.get("provider") == "sharadar_direct" else None)
                    policy_files = {"settlement_reviews": market.settlement_review_path,
                                    "fx_reference": market.fx_path, "otc_notices": notice_file}
                    policy_hashes = {key: checksum(path) if path and path.is_file() else None
                                     for key, path in policy_files.items()}
                    review_file = market.action_review_path
                    review_hash = checksum(review_file) if review_file and review_file.is_file() else None
                    notices = load_otc_notices(notice_file) if notice_file else None
                    result = inspect_market(market, otc_notices=notices)
                    for key, path in policy_files.items():
                        if (checksum(path) if path and path.is_file() else None)!=policy_hashes[key]:
                            raise ValueError(f'{key} changed during preflight.')
                    result['additional_policy_hashes']=policy_hashes
                    if review_hash and checksum(review_file) != review_hash:
                        raise ValueError("Action review policy changed during preflight.")
                    result["action_review_sha256"] = review_hash
                result.update(snapshot=report["snapshot"], normalization=normalized["normalization_id"],
                              normalized_manifest_sha256=normalized_hash)
                write_json(output / "preflight.json",result)
                return {"report": (output/"preflight.json").relative_to(paths.root).as_posix(),
                        "warnings": result["warnings"], "unresolved_factor_changes": result["factor_changes_without_split_rows"]["count"],
                        "reviewed_factor_changes": result["reviewed_factor_changes"]["count"]}
            quality = stage("preflight",preflight)
            report["warnings"] = local["warnings"] + quality["warnings"]
            report["backtest_readiness"] = "ready_with_review_items" if report["warnings"] else "structural_checks_passed"
            for warning in report["warnings"]:
                emit(f"Readiness warning: {warning}")
            if strict and report["warnings"]:
                raise ValueError("Strict readiness requires resolving pipeline warnings. Dataset retained; published pointer unchanged.")
            if checksum(normalized_path) != normalized_hash:
                raise ValueError("Normalization changed during preflight.")
            stage("publication",lambda:publish_snapshot(paths,report["snapshot"],normalized_path,normalized,file,output,
                publish=publish,readiness=report["backtest_readiness"],
                reject_older_download=report["download_requested"]))
            report.update(status="complete",completed_at=utc_now(),normalized_manifest_sha256=normalized_hash)
        except (Exception,KeyboardInterrupt) as error:
            name=report.get("current_stage","initialization")
            if name == "download":
                report["failure"]={"kind":"download","exception":type(error).__name__,
                    "message":str(error) if isinstance(error, PipelineConfigurationError) else
                        "Download did not finish. Upstream messages are omitted to avoid exposing credentials; use the printed resume command."}
            else:
                report["failure"]=failure_diagnostic(error,name)
            report.update(status="failed",stopped_at=utc_now())
            report["stages"].setdefault(name,{})["status"]="failed"
            emit(f"Data pipeline stopped: {report['failure']['message']}")
        finally:
            report["profile"]=profiler.finish()
            write_json(file,report)
        if report["status"] == "complete" and report["stages"]["publication"]["result"]["published"]:
            try:
                result = _sync_tldr_snapshot(paths)
            except (OSError, RuntimeError, ValueError) as error:
                result = {"status": "warning", "reason": f"Could not update TLDR.md ({type(error).__name__})."}
                emit("Published snapshot is ready. " + result["reason"])
            if result["status"] == "updated":
                emit(f"Updated TLDR.md SNAPSHOT_ID to {result['snapshot']}.")
            report["tldr_snapshot"] = result
            write_json(file, report)
        if report["status"] == "complete" and report["download_requested"] and publish and not keep_snapshots:
            from shiny_alpha.data.retention import prune_snapshots
            try:
                with exclusive_lock(paths.data / "cache/locks/publication.lock"):
                    report["retention"] = prune_snapshots(paths, "sharadar", report["snapshot"], emit=emit)
            except (RuntimeError, OSError):
                warning = "Snapshot cleanup skipped: could not lock the published dataset."
                emit(warning)
                report["retention"] = {"removed": [], "warnings": [warning]}
            write_json(file, report)
        emit(f"Data pipeline {report['status']} ({report.get('backtest_readiness','not_ready')}): {paths.get_display_uri(file)}")
        return file

"""Offline staged processing with resumable artifacts and atomic publication."""

import json
import re

from shiny_alpha.core.locking import exclusive_lock
from shiny_alpha.core.observability import RunProfiler, failure_diagnostic
from shiny_alpha.core.settings import ProcessingSettings
from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.data.normalization import latest_normalization, normalize_snapshot
from shiny_alpha.data.retention import snapshot_timestamp
from shiny_alpha.data.snapshots import manifest_difference
from shiny_alpha.data.storage.catalog import build_catalog, catalog_path
from shiny_alpha.data.validation import audit_snapshot, read_manifest, PROCESSING_VERSION
from shiny_alpha.research.readiness import check_files, research_check


def publish_snapshot(paths, snapshot, normalized_path, normalized, report_path, output, *,
                     publish=True, readiness=None, reject_older_download=False):
    """Atomic pointer publication shared by local processing and full acquisition."""
    pointer = paths.data / "catalog/current.json"
    with exclusive_lock(paths.data / "cache/locks/publication.lock"):
        if pointer.is_file():
            previous = json.loads(pointer.read_text())
            if publish and reject_older_download:
                previous_time = snapshot_timestamp(previous["snapshot"])
                current_time = snapshot_timestamp(snapshot)
                if previous_time and current_time and current_time < previous_time:
                    raise ValueError("A newer download is already published. Use --no-publish to finish this older workflow.")
            prior_path = (paths.root / previous["normalized_manifest"]).resolve()
            if not prior_path.is_relative_to((paths.data / "normalized").resolve()):
                raise ValueError("Published manifest path is outside normalized data.")
            if checksum(prior_path) != previous["normalized_manifest_sha256"]:
                raise ValueError("Published baseline manifest changed.")
            difference = manifest_difference(json.loads(prior_path.read_text()), normalized)
            write_json(output / "snapshot_difference.json", difference)
            incompatible = difference["removed_tables"] or any(
                entry["removed_columns"] or entry["type_changes"] or entry["unit_changes"]
                for entry in difference["tables"].values())
            if publish and incompatible:
                raise ValueError("Schema/units removed or changed versus the published baseline. Review snapshot_difference.json; --no-publish retains the candidate without changing current.json.")
        if publish:
            payload = {"snapshot": snapshot, "normalization": normalized["normalization_id"],
                "normalized_manifest": normalized_path.relative_to(paths.root).as_posix(),
                "normalized_manifest_sha256": checksum(normalized_path), "published_at": utc_now(),
                "pipeline_report": report_path.relative_to(paths.root).as_posix(),
                "historical_value_diff": "not performed; use snapshot-diff --table for exact comparisons"}
            if readiness is not None:
                payload["readiness"] = readiness
            write_json(pointer, payload)
    return {"published": publish, "pointer": pointer.relative_to(paths.root).as_posix() if publish else None}


def process_snapshot(paths, snapshot, *, resume=None, benchmark="SPY", memory_limit=None, threads=None, publish=True, emit=print):
    settings = ProcessingSettings.load(paths)
    memory_limit, threads = memory_limit or settings.memory_limit, threads if threads is not None else settings.threads
    source_folder, source = read_manifest(paths, snapshot)
    if source.get("status") != "complete" or (source_folder / ".download.lock").exists():
        raise ValueError("Complete the download before processing a snapshot.")
    if resume and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", resume):
        raise ValueError("Resume with a pipeline run ID, not a path.")
    output = paths.data / "experiments/pipelines" / snapshot / (resume or new_run_id())
    output.mkdir(parents=True, exist_ok=True)
    file = output / "pipeline.json"
    fingerprint = checksum(source_folder / "manifest.json")
    report = json.loads(file.read_text()) if resume and file.exists() else {
        "snapshot": snapshot, "pipeline_id": output.name, "created_at": utc_now(),
        "source_manifest_sha256": fingerprint, "stages": {}}
    if resume and not file.exists():
        raise ValueError("The requested pipeline run does not exist.")
    if report["source_manifest_sha256"] != fingerprint:
        raise ValueError("The source manifest changed; create a new processing run.")
    emit(f"Processing run: {output.name}")
    profiler = RunProfiler()
    locked = False
    def stage(name, operation):
        report.update(status="running", current_stage=name)
        report["stages"][name] = {"status": "running"}
        write_json(file, report)
        emit(f"Processing stage: {name}")
        with profiler.stage(name):
            value = operation()
        report["stages"][name] = {"status": "complete", "result": value}
        write_json(file, report)
        return value
    try:
        with exclusive_lock(paths.data / "cache/locks" / f"process-{snapshot}.lock"):
            locked = True
            # A resumed audit is reusable only after rehashing the actual archives.
            def source_integrity():
                for table in source["requested_tables"]:
                    if checksum(source_folder / f"{table}.csv.zip") != source["tables"][table]["sha256"]:
                        raise ValueError(f"Raw archive changed: {table}; restore it or download a new snapshot.")
                return {"archives_checked": len(source["requested_tables"])}
            prior_audit = report["stages"].get("audit", {}).get("result", {}).get("path")
            stage("source_integrity", source_integrity)
            def audit():
                previous = (paths.root / prior_audit).resolve() if prior_audit else None
                if previous and not previous.is_relative_to((paths.data / "experiments/data_audits" / snapshot).resolve()):
                    raise ValueError("Saved audit path is outside this snapshot's audit directory.")
                existing = json.loads(previous.read_text()) if previous and previous.is_file() else {}
                if (existing.get("status") == "passed" and existing.get("schema_version") == PROCESSING_VERSION
                        and existing.get("source_manifest_sha256") == fingerprint):
                    return {"path": prior_audit, "reused": True}
                path = audit_snapshot(paths, snapshot, emit=emit)
                if json.loads(path.read_text())["status"] != "passed":
                    raise ValueError(f"Audit failed. Inspect {paths.get_display_uri(path)}")
                return {"path": path.relative_to(paths.root).as_posix(), "reused": False}
            stage("audit", audit)
            def normalization():
                try:
                    path, normalized = latest_normalization(paths, snapshot)
                except ValueError:
                    path, normalized = None, {}
                reuse = (normalized.get("source_manifest_sha256") == fingerprint
                         and set(normalized.get("tables", {})) == set(source["requested_tables"]))
                if not reuse:
                    path = normalize_snapshot(paths, snapshot, memory_limit, threads, emit=emit)
                    normalized = json.loads(path.read_text())
                check_files(path.parent, normalized, True)
                return {"path": path.relative_to(paths.root).as_posix(), "reused": reuse}
            stage("normalization", normalization)
            normalized_path, normalized = latest_normalization(paths, snapshot)
            stage("catalog", lambda: {"path": str((catalog_path(paths, normalized) if catalog_path(paths, normalized).is_file()
                    else build_catalog(paths, snapshot, emit=emit)).relative_to(paths.root))})
            def check():
                path = research_check(paths, snapshot, benchmark, True, memory_limit, threads, emit=emit)
                if json.loads(path.read_text())["status"] != "passed":
                    raise ValueError(f"Research checks failed. Inspect {paths.get_display_uri(path)}")
                return {"path": path.relative_to(paths.root).as_posix()}
            stage("research_check", check)
            if checksum(source_folder / "manifest.json") != fingerprint:
                raise ValueError("Source manifest changed while processing.")
            stage("publication", lambda: publish_snapshot(paths,snapshot,normalized_path,normalized,file,output,publish=publish))
            report.update(status="complete", completed_at=utc_now())
    except (Exception, KeyboardInterrupt) as error:
        if not locked:
            raise
        report.update(status="failed", failure=failure_diagnostic(error, profiler.current_stage), stopped_at=utc_now())
        if profiler.current_stage in report["stages"]:
            report["stages"][profiler.current_stage]["status"] = "failed"
        emit(f"Processing failed: {error}")
    finally:
        report["profile"] = profiler.finish()
        if locked:
            write_json(file, report)
    emit(f"Processing {report['status']}: {paths.get_display_uri(file)}")
    return file

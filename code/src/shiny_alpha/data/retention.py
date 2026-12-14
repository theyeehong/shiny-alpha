"""Remove older, superseded provider snapshots after successful publication."""

import json
import re
import shutil

from shiny_alpha.core.locking import exclusive_lock


_SNAPSHOT_ID = re.compile(r"[0-9]{8}T[0-9]{6}Z_[a-f0-9]{8}")
_POLICIES = {
    "sharadar": ("sharadar_direct", "current.json", "requested_tables"),
    "fred": ("fred", "fred_current.json", "series"),
}


def _read(path):
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object.")
    return result


def _managed(path, data_dir):
    # Reject links/junctions along the whole provider path, including Windows
    # junctions for which is_symlink() alone isn't sufficient.
    if path.is_symlink() or path.resolve() != data_dir / path.relative_to(data_dir):
        raise ValueError("Managed path resolves outside its expected location.")
    return path


def _candidate_manifest(folder, identity):
    item = _read(folder / "manifest.json")
    if (item.get("provider"), item.get("run_id"), item.get("status")) != (identity, folder.name, "complete"):
        raise ValueError("Snapshot manifest is incomplete or does not match.")
    return item


def snapshot_timestamp(snapshot):
    """The sortable UTC prefix; random suffixes carry no ordering."""
    return snapshot[:16] if isinstance(snapshot, str) and _SNAPSHOT_ID.fullmatch(snapshot) else None


def _referenced(data, provider, snapshot):
    experiments = data / "experiments"
    if provider == "sharadar":
        # Saved outputs remain reproducible, including failed diagnostics and
        # active backtests. The run directory is reserved before inputs open.
        return (experiments / "backtests" / snapshot).exists()
    # Reserve the same namespace for future macro runs and retain snapshots
    # explicitly named by backtest manifests using the documented field.
    if (experiments / "macro_backtests" / snapshot).exists():
        return True
    for path in (experiments / "backtests").glob("*/*/manifest.json"):
        if _read(path).get("fred_snapshot") == snapshot:
            return True
    return False


def prune_snapshots(paths, provider, current, *, emit=print):
    """Best effort. Never delete the current, newer, unverified or referenced input."""
    identity, pointer_name, scope_key = _POLICIES[provider]
    result = {"removed": [], "kept": {}, "warnings": []}
    data = paths.data.resolve()
    cutoff = snapshot_timestamp(current)
    if cutoff is None:
        return result
    if paths.data.is_symlink() or data != paths.root.resolve() / "data":
        result["warnings"].append("Snapshot cleanup skipped: data is linked to another location.")
        emit(result["warnings"][-1])
        return result
    try:
        raw = _managed(data / "raw" / provider / "snapshots", data)
        normalized = _managed(data / "normalized" / provider, data)
        catalog = _managed(data / "catalog", data)
        published = _read(catalog / pointer_name)
        if published.get("snapshot") != current:
            raise ValueError("Snapshot is no longer current.")
        replacement = _candidate_manifest(_managed(raw / current, data), identity)
        scope = set(replacement[scope_key])
        if not scope:
            raise ValueError("No validated replacement datasets.")
        folders = sorted(raw.iterdir())
    except (OSError, ValueError, KeyError, TypeError):
        result["warnings"].append("Snapshot cleanup skipped: could not verify the published replacement.")
        emit(result["warnings"][-1])
        return result
    for path in folders:
        snapshot = path.name
        # Same-second IDs are unordered; retain them until a later refresh.
        stamp = snapshot_timestamp(snapshot)
        if stamp is None or stamp >= cutoff:
            continue
        try:
            folder = _managed(path, data)
            norm = _managed(normalized / snapshot, data)
            if not folder.is_dir() or not (folder / "manifest.json").is_file():
                continue
            if provider == "sharadar" and not norm.is_dir():
                result["kept"][snapshot] = "not processed; may be needed for resume"
                continue
            # This is also held by local processing. Full workflow publication
            # is serialized by its own provider lock.
            with (exclusive_lock(data / "cache/locks" / f"process-{snapshot}.lock"),
                  exclusive_lock(data / "cache/locks" / f"retain-{snapshot}.lock")):
                if (folder / ".download.lock").exists() or _referenced(data, provider, snapshot):
                    result["kept"][snapshot] = "active download or saved backtest"
                    continue
                item = _candidate_manifest(folder, identity)
                if not set(item[scope_key]) <= scope:
                    result["kept"][snapshot] = "contains datasets not in the replacement"
                    continue
                if (provider == "fred" and (replacement["observation_start"] > item["observation_start"]
                                            or replacement["as_of"] < item["as_of"])
                        or provider == "sharadar" and (item.get("history") != "full"
                                                      or replacement.get("history") != "full")):
                    result["kept"][snapshot] = "history not covered by the replacement"
                    continue
                if provider == "sharadar" and any(
                    generation.name.endswith(".building") for generation in norm.iterdir()
                ):
                    result["kept"][snapshot] = "normalization in progress or unfinished"
                    continue
                files = []
                if provider == "sharadar":
                    pattern = re.compile(rf"sharadar_{snapshot}_[0-9]{{8}}T[0-9]{{6}}Z_[a-f0-9]{{8}}\.duckdb")
                    files = [_managed(file, data) for file in catalog.glob(f"sharadar_{snapshot}_*.duckdb")
                             if pattern.fullmatch(file.name) and file.is_file()]
                    if any(file.with_suffix(".duckdb.wal").exists() for file in files):
                        result["kept"][snapshot] = "catalog has an active or unfinished write"
                        continue
                # Validate all resolved targets before changing any files.
                for file in files:
                    file.unlink()
                if norm.is_dir():
                    shutil.rmtree(norm)
                shutil.rmtree(folder)
                result["removed"].append(snapshot)
                emit(f"Removed superseded {provider} snapshot: {snapshot}")
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            result["warnings"].append(f"Skipped or could not finish cleanup of {provider} snapshot {snapshot}.")
            emit(result["warnings"][-1])
    return result

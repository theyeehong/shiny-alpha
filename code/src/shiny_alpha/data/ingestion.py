"""Versioned raw acquisitions with atomic completion and verifiable manifests."""

import csv
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import time
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from shiny_alpha.core.config import DownloadSettings
from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.providers.sharadar import REQUIRED_COLUMNS, TABLES, ProviderError, SharadarClient


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ_") + uuid4().hex[:8]


def checksum(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def write_json(path: Path, payload: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def validate_header(header: list[str], table: str) -> None:
    if not header or len(header) != len(set(header)):
        raise ProviderError("CSV has an empty or duplicate-column header.")
    required = REQUIRED_COLUMNS.get(table, {"ticker"})
    if required - set(header):
        raise ProviderError(f"CSV schema is missing required columns for {table}.")
    if table == "fundamentals" and not ({"date", "datekey"} & set(header)):
        raise ProviderError("Fundamentals CSV is missing the filing-date field.")


def inspect_zip(path: Path, table: str) -> list[dict]:
    try:
        with ZipFile(path) as archive:
            bad_member = archive.testzip()  # Stream decompression and CRC; never extract raw files.
            if bad_member is not None:
                raise ProviderError("ZIP integrity check failed.")
            members = [member for member in archive.infolist()
                       if not member.is_dir() and member.filename.lower().endswith(".csv")]
            if not members:
                raise ProviderError("Download is not a ZIP containing CSV data.")
            result = []
            for member in members:
                with archive.open(member) as source:
                    reader = csv.reader(io.TextIOWrapper(source, encoding="utf-8-sig", newline=""))
                    header = next(reader, [])
                    validate_header(header, table)
                    if next(reader, None) is None:
                        raise ProviderError("CSV contains no data rows.")
                result.append({"name": member.filename, "uncompressed_bytes": member.file_size,
                               "columns": header})
            return result
    except (BadZipFile, UnicodeError, csv.Error, EOFError, RuntimeError) as error:
        if isinstance(error, ProviderError):
            raise
        raise ProviderError(f"Downloaded archive validation failed ({type(error).__name__}).") from None


def download_snapshot(paths: ProjectPaths, settings: DownloadSettings, client: SharadarClient,
                      run_id: str | None = None, emit=print) -> Path:
    if not set(settings.tables) <= TABLES:
        raise ProviderError("Configuration contains an unknown Sharadar table.")
    resume = run_id is not None
    run_id = run_id or new_run_id()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", run_id):
        raise ProviderError("Invalid run identifier.")
    folder = paths.raw / "sharadar" / "snapshots" / run_id
    manifest_path = folder / "manifest.json"
    if resume and not manifest_path.is_file():
        raise ProviderError("Cannot resume: snapshot manifest does not exist.")
    folder.mkdir(parents=True, exist_ok=True)
    # A single-writer lock prevents concurrent processes from corrupting a run.
    lock = folder / ".download.lock"
    try:
        lock.touch(exist_ok=False)
    except FileExistsError:
        raise ProviderError("This snapshot is locked by another download; see the download guide.") from None
    try:
        if resume:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (manifest.get("provider") != "sharadar_direct" or
                manifest.get("history") != settings.history or
                manifest.get("requested_tables") != list(settings.tables)):
                raise ProviderError("Resume configuration differs from the original snapshot.")
        else:
            manifest = {"schema_version": 1, "run_id": run_id, "provider": "sharadar_direct",
                        "history": settings.history, "started_at": utc_now(),
                        "requested_tables": list(settings.tables), "tables": {}}
        manifest["status"] = "in_progress"
        write_json(manifest_path, manifest)
        emit(f"Snapshot: {run_id}")
        for table in settings.tables:
            final = folder / f"{table}.csv.zip"
            existing = manifest["tables"].get(table, {})
            if existing.get("status") == "complete":
                if not final.is_file() or checksum(final) != existing.get("sha256"):
                    raise ProviderError(f"Completed {table} archive is missing or changed; investigate before resuming.")
                emit(f"{table}: verified existing download; skipping")
                continue
            manifest["tables"][table] = {"status": "downloading", "started_at": utc_now()}
            write_json(manifest_path, manifest)
            emit(f"{table}: requesting full-history bulk download")
            last_report = time.monotonic()

            def progress(written, total):
                nonlocal last_report
                if time.monotonic() - last_report >= 15:
                    suffix = f" / {total / 1024**2:.1f} MiB" if total is not None else ""
                    emit(f"{table}: {written / 1024**2:.1f} MiB{suffix}")
                    last_report = time.monotonic()

            partial = folder / f"{table}.csv.zip.part"
            try:
                metadata = client.download_bulk(table, partial, progress)
                emit(f"{table}: checking ZIP integrity, CSV schema and SHA-256")
                members = inspect_zip(partial, table)
                digest = checksum(partial)
                partial.replace(final)
                manifest["tables"][table].update(
                    status="complete", completed_at=utc_now(), filename=final.name,
                    sha256=digest, members=members, **metadata)
                write_json(manifest_path, manifest)
                emit(f"{table}: complete ({metadata['bytes'] / 1024**2:.1f} MiB)")
            except (Exception, KeyboardInterrupt):
                # Intentionally exclude exception messages: upstream errors may contain secrets.
                manifest["tables"][table].update(status="interrupted", interrupted_at=utc_now())
                manifest["status"] = "interrupted"
                write_json(manifest_path, manifest)
                raise
        manifest.update(status="complete", completed_at=utc_now())
        write_json(manifest_path, manifest)
        emit(f"Complete: {paths.get_display_uri(manifest_path)}")
        return manifest_path
    finally:
        lock.unlink(missing_ok=True)
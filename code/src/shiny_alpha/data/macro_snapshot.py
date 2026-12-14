"""Locate and verify a local normalized FRED/ALFRED snapshot."""

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path

from shiny_alpha.data.ingestion import checksum
from shiny_alpha.data.retention import snapshot_timestamp


@dataclass(frozen=True)
class MacroSnapshot:
    snapshot: str
    manifest: Path
    parquet: Path
    as_of: date
    manifest_sha256: str
    parquet_sha256: str

    def verify(self):
        if checksum(self.manifest) != self.manifest_sha256 or checksum(self.parquet) != self.parquet_sha256:
            raise ValueError("FRED snapshot files changed or failed checksum verification.")

    def provenance(self, paths):
        return {"snapshot": self.snapshot, "as_of": self.as_of.isoformat(),
                "manifest": self.manifest.relative_to(paths.root).as_posix(),
                "manifest_sha256": self.manifest_sha256, "observations_sha256": self.parquet_sha256}


def resolve_macro_snapshot(paths, snapshot=None, *, required_series=()):
    pointer = None
    if snapshot is None:
        try:
            pointer = json.loads((paths.data / "catalog/fred_current.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ValueError("No published FRED/ALFRED snapshot. Run shiny-alpha fred-pipeline first.") from None
        snapshot = pointer["snapshot"]
    if not snapshot_timestamp(snapshot):
        raise ValueError("Use a FRED snapshot ID, not a path.")
    folder = paths.data / "normalized/fred" / snapshot
    manifest = folder / "manifest.json"
    parquet = folder / "observations.parquet"
    if (manifest.resolve() != paths.root.resolve() / "data/normalized/fred" / snapshot / manifest.name
            or parquet.resolve() != manifest.resolve().parent / parquet.name):
        raise ValueError("FRED snapshot paths escape the expected normalized directory.")
    if not manifest.is_file() or not parquet.is_file():
        raise ValueError(f"FRED snapshot {snapshot} is missing. Refresh with shiny-alpha fred-pipeline or restore it.")
    manifest_hash = checksum(manifest)
    source = json.loads(manifest.read_text(encoding="utf-8"))
    if (source.get("run_id"), source.get("status"), source.get("provider"), source.get("observations")) != (
        snapshot, "complete", "fred", parquet.name
    ):
        raise ValueError("Unrecognized normalized FRED snapshot.")
    if pointer and (pointer["normalized_manifest_sha256"] != manifest_hash
                    or (paths.root / pointer["normalized_manifest"]).resolve() != manifest.resolve()
                    or pointer["as_of"] != source["as_of"]):
        raise ValueError("The published FRED pointer does not match the normalized snapshot.")
    missing = set(required_series) - source.get("series", {}).keys()
    if missing:
        refresh = "shiny-alpha fred-pipeline --include-credit-spread" if "BAA" in missing else "shiny-alpha fred-pipeline"
        raise ValueError(f"FRED snapshot lacks {', '.join(sorted(missing))}. Refresh with {refresh}.")
    result = MacroSnapshot(snapshot, manifest, parquet, date.fromisoformat(source["as_of"]),
                           manifest_hash, source["observations_sha256"])
    result.verify()
    return result

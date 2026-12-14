"""Small dependency-free configuration layer for the download milestone."""

from dataclasses import dataclass
import os
from pathlib import Path
import tomllib


def read_env(path: Path, *, keys: set[str] | None = None) -> dict[str, str]:
    """Read literal KEY=value pairs, optionally limited to selected settings."""
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if keys is not None and key not in keys:
            continue
        if not separator or not key.isidentifier():
            raise ValueError("Invalid .env entry; expected KEY=value.")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values.setdefault(key, value)
    return values


def load_env(path: Path) -> None:
    """Load literal settings without overriding the environment."""
    for key, value in read_env(path).items():
        os.environ.setdefault(key, value)


@dataclass(frozen=True)
class DownloadSettings:
    tables: tuple[str, ...]
    history: str = "full"
    timeout_seconds: int = 60
    attempts: int = 4
    retry_delay_seconds: float = 2
    chunk_bytes: int = 1024 * 1024

    def __post_init__(self) -> None:
        if self.history != "full":
            raise ValueError("This project requires history='full'; refusing a shorter history.")
        if not self.tables or len(set(self.tables)) != len(self.tables):
            raise ValueError("Specify a nonempty list of distinct table names.")
        if self.timeout_seconds <= 0 or self.attempts < 1 or self.chunk_bytes < 1:
            raise ValueError("Timeout, attempts and chunk_bytes must be positive.")
        if self.retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds cannot be negative.")

    @classmethod
    def load(cls, path: Path) -> "DownloadSettings":
        with path.open("rb") as handle:
            settings = tomllib.load(handle)["download"]
        if settings.pop("provider", None) != "sharadar_direct":
            raise ValueError("This adapter supports direct Sharadar subscriptions only.")
        settings["tables"] = tuple(settings["tables"])
        return cls(**settings)

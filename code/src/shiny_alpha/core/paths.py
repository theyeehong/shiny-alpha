"""Native paths anchored to the project, independent of the working directory."""

from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class ProjectPaths:
    root: Path

    @classmethod
    def discover(cls, root: str | Path | None = None) -> "ProjectPaths":
        candidate = root or os.getenv("SHINY_ALPHA_PROJECT_ROOT")
        if candidate:
            resolved = Path(candidate).expanduser().resolve()
            if not (resolved / "code").is_dir() or not (resolved / "data").is_dir():
                raise ValueError("Project root must contain both code/ and data/.")
            return cls(resolved)
        for parent in Path(__file__).resolve().parents:
            if (parent / "code" / "pyproject.toml").is_file() and (parent / "data").is_dir():
                return cls(parent)
        raise ValueError("Set SHINY_ALPHA_PROJECT_ROOT to your native project directory.")

    @property
    def code(self) -> Path:
        return self.root / "code"

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def raw(self) -> Path:
        return self.data / "raw"

    def get_uri(self, path: Path | None = None) -> str:
        """Convert a native resolved path to a URI only when required."""
        return (path if path is not None else self.data).expanduser().resolve().as_uri()

    def get_display_uri(self, path: Path | None = None) -> str:
        from pathlib import PureWindowsPath

        resolved = (
            path if path is not None else self.data
        ).expanduser().resolve()

        parts = resolved.parts

        if (
            len(parts) >= 3
            and parts[:2] == ("/", "mnt")
            and len(parts[2]) == 1
            and parts[2].lower() in "abcdefghijklmnopqrstuvwxyz"
        ):
            return PureWindowsPath(
                f"{parts[2].upper()}:/", *parts[3:]
            ).as_uri()

        return resolved.as_uri()
"""Credential-free code provenance, stage timings and actionable failures."""

from contextlib import contextmanager
import hashlib
from importlib import metadata
import os
import platform
import re
import subprocess
import threading
import time

from shiny_alpha.data.ingestion import checksum
from shiny_alpha.data.storage.engine import literal


def runtime_provenance(paths):
    files = sorted((paths.code / "src").rglob("*.py"))
    if (paths.code / "pyproject.toml").is_file():
        files.append(paths.code / "pyproject.toml")
    digest = hashlib.sha256()
    for file in files:
        digest.update(file.relative_to(paths.code).as_posix().encode() + b"\0" + checksum(file).encode() + b"\n")
    packages = {}
    for name in ("duckdb", "reportlab", "streamlit", "plotly", "pandas", "numpy", "psutil"):
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            pass
    result = {"python": platform.python_version(), "implementation": platform.python_implementation(),
              "system": platform.system(), "machine": platform.machine(), "logical_cpus": os.cpu_count(),
              "wsl": "microsoft" in platform.release().lower(), "packages": packages,
              "code_sha256": digest.hexdigest(), "code_files": len(files),
              "code_hash_scope": "src/**/*.py and pyproject.toml; configurations/input hashes are recorded separately"}
    try:
        root = subprocess.run(["git", "-C", str(paths.code), "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, timeout=3, check=True)
        from pathlib import Path
        if Path(root.stdout.strip()).resolve() in {paths.root.resolve(), paths.code.resolve()}:
            result["git_commit"] = subprocess.run(["git", "-C", str(paths.code), "rev-parse", "HEAD"],
                capture_output=True, text=True, timeout=3, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return result


class RunProfiler:
    def __init__(self):
        self.started = time.perf_counter()
        self.stages = []
        self.current_stage = "initialization"
        self._simulation_steps = {}
        self._step_children = []
        self.peak_rss = None
        self._stop, self._thread = threading.Event(), None
        try:
            import psutil
            self.process = psutil.Process()
            self._sample()
            self._thread = threading.Thread(target=self._monitor, daemon=True)
            self._thread.start()
        except ImportError:
            self.process = None

    def _sample(self):
        try:
            rss = self.process.memory_info().rss
            self.peak_rss = max(self.peak_rss or 0, rss)
        except (OSError, RuntimeError):
            pass

    def _monitor(self):
        while not self._stop.wait(.1):
            self._sample()

    @contextmanager
    def stage(self, name):
        self.current_stage = name
        start = time.perf_counter()
        status = "complete"
        try:
            yield
        except BaseException:
            status = "failed"
            raise
        finally:
            self.stages.append({"stage": name, "seconds": time.perf_counter() - start, "status": status})

    @contextmanager
    def simulation_step(self, name):
        """Aggregate repeated phases, charging nested operations only once."""
        self._step_children.append(0.0)
        start = time.perf_counter()
        try:
            yield
        finally:
            elapsed = time.perf_counter() - start
            children = self._step_children.pop()
            if self._step_children:
                self._step_children[-1] += elapsed
            step = self._simulation_steps.setdefault(name, {"step": name, "seconds": 0.0, "calls": 0})
            step["seconds"] += elapsed - children
            step["calls"] += 1

    def finish(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
            self._sample()
        report = {"elapsed_seconds": time.perf_counter() - self.started, "stages": self.stages,
                  "sampled_peak_process_rss_bytes": self.peak_rss,
                  "memory_measurement": "Process RSS sampled every 100 ms; may miss short peaks and includes pre-existing process memory. Null when psutil is unavailable."}
        simulation = next((stage for stage in self.stages if stage["stage"] == "simulation"), None)
        if simulation and self._simulation_steps:
            steps = sorted(self._simulation_steps.values(), key=lambda step: (-step["seconds"], step["step"]))
            report["simulation_breakdown"] = {
                "seconds": simulation["seconds"],
                "steps": steps,
                "unattributed_seconds": simulation["seconds"] - sum(step["seconds"] for step in steps),
            }
        return report


def failure_diagnostic(error, stage):
    from shiny_alpha.backtest.models import BacktestDataError
    from shiny_alpha.research.accounting import AccountingError
    kind = ("accounting" if isinstance(error, AccountingError) else
            "data" if isinstance(error, BacktestDataError) else
            "data" if stage in {"source_integrity", "input_integrity", "data_preflight", "research_check"} else
            "configuration" if isinstance(error, (ValueError, TypeError)) else
            "interrupted" if isinstance(error, KeyboardInterrupt) else "infrastructure")
    message = str(error)
    match = re.search(r"(?:for|held) ([A-Z][A-Z0-9.\-]{0,20}) on (\d{4}-\d{2}-\d{2})", message)
    result = {"kind": kind, "stage": stage, "exception": type(error).__name__, "message": message}
    if match:
        ticker, day = match.groups()
        result.update(ticker=ticker, date=day, diagnostic_sql=[
            f"SELECT * FROM stocks WHERE ticker={literal(ticker)} AND date BETWEEN DATE {literal(day)} - INTERVAL 7 DAY AND DATE {literal(day)} + INTERVAL 7 DAY ORDER BY date;",
            f"SELECT * FROM actions WHERE ticker={literal(ticker)} AND date BETWEEN DATE {literal(day)} - INTERVAL 7 DAY AND DATE {literal(day)} + INTERVAL 7 DAY ORDER BY date;"])
    result["next_step"] = {"accounting": "Inspect accounting.json and the failed session before trusting performance.",
        "data": "Inspect source observations/actions and documented event policy; do not manufacture an exit or distribution.",
        "configuration": "Review the effective saved configuration and missing prerequisites.",
        "interrupted": "Partial run retained. Start a new backtest; portfolio-loop continuation is not supported.",
        "infrastructure": "Check the named stage, dependency versions, available memory and filesystem permissions."}[kind]
    return result

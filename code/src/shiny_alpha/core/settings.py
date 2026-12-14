"""Shared processing defaults; explicit command/experiment settings take precedence."""

from dataclasses import dataclass, asdict
import tomllib

from shiny_alpha.data.storage.engine import processing_config


@dataclass(frozen=True)
class ProcessingSettings:
    memory_limit: str = "8GB"
    threads: int = 4

    @classmethod
    def load(cls, paths):
        file = paths.code / "configs/runtime.toml"
        values = tomllib.loads(file.read_text(encoding="utf-8")).get("processing", {}) if file.exists() else {}
        unknown = set(values) - {"memory_limit", "threads"}
        if unknown:
            raise ValueError(f"Unknown runtime processing settings: {', '.join(sorted(unknown))}")
        settings = cls(**values)
        processing_config(settings.memory_limit, settings.threads, paths.data / "cache")
        return settings

    def to_dict(self):
        return asdict(self)


def configuration_warnings(config):
    warnings = []
    capacity = config.holdings * config.max_weight
    if abs(capacity - 1) < 1e-10 and config.allocation != "equal_weight":
        warnings.append(f"{config.holdings} holdings at a {config.max_weight:.0%} cap can force equal weights when all selections are present; allocation differences may disappear.")
    elif capacity < 1 - 1e-10:
        warnings.append(f"Position count and cap permit at most {capacity:.1%} allocated weight before the cash reserve; remaining weight stays in cash.")
    if config.strategy in {"momentum", "composite_momentum"} and config.rebalance == "weekly" and config.momentum_anchor == "month_end":
        warnings.append("Weekly rebalancing retains month-end momentum anchors; momentum rankings can remain unchanged between monthly anchor updates.")
    if config.threads > 8:
        warnings.append("A high DuckDB thread count does not parallelize the sequential portfolio loop; use recorded timings and memory measurements to compare settings.")
    return warnings

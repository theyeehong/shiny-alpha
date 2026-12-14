from dataclasses import dataclass
from datetime import date
from typing import Protocol


@dataclass(frozen=True)
class AllocationContext:
    asof: date
    market: object

    def returns_window(self, tickers: list[str], sessions: int):
        """Future risk/optimization implementations receive an enforced past-only window."""
        return self.market.returns_window(self.asof, tickers, sessions)


class PortfolioConstructor(Protocol):
    def weights(self, candidates, context: AllocationContext) -> dict[str, float]: ...


def capped_weights(raw: dict[str, float], cap: float) -> dict[str, float]:
    """Proportional water filling; infeasible full investment leaves explicit cash."""
    import math
    if any(not math.isfinite(value) or value <= 0 for value in raw.values()):
        raise ValueError("Raw allocation weights must be finite and positive.")
    remaining, result, budget = dict(raw), {}, min(1.0, len(raw) * cap)
    while remaining:
        total = sum(remaining.values())
        proposed = {name: budget * value / total for name, value in remaining.items()}
        capped = [name for name, value in proposed.items() if value > cap + 1e-12]
        if not capped:
            result.update(proposed)
            break
        for name in capped:
            result[name] = cap
            budget -= cap
            remaining.pop(name)
    return result

from dataclasses import dataclass
from datetime import date
from typing import Protocol


@dataclass(frozen=True)
class Candidate:
    ticker: str
    security_id: str
    score: float
    raw_close: float
    volatility: float | None
    average_dollar_volume: float | None


class Signal(Protocol):
    def candidates(self, market, asof: date) -> list[Candidate]: ...

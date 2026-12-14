from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
import math

from shiny_alpha.execution.fees.base import money


class BacktestDataError(RuntimeError):
    """An unresolved input prevents defensible portfolio accounting."""


@dataclass(frozen=True)
class Bar:
    ticker: str
    date: date
    open: float | None
    close: float | None
    closeadj: float | None
    closeunadj: float | None
    volume: float | None

    @property
    def factor(self) -> float:
        if not self.close or not self.closeunadj or self.close <= 0 or self.closeunadj <= 0:
            raise BacktestDataError(f"Invalid raw/split-adjusted close for {self.ticker} on {self.date}.")
        result = self.closeunadj / self.close
        if not math.isfinite(result) or result <= 0:
            raise BacktestDataError("Invalid split adjustment factor.")
        return result

    @property
    def raw_open(self) -> Decimal:
        self.factor
        if self.open is None or not math.isfinite(self.open) or self.open <= 0:
            raise BacktestDataError(f"Unusable opening price for {self.ticker} on {self.date}.")
        return money(self.open) * money(self.closeunadj) / money(self.close)

    @property
    def raw_close(self) -> Decimal:
        value = money(self.closeunadj) if self.closeunadj is not None else Decimal(0)
        if value <= 0:
            raise BacktestDataError(f"Unusable held closing price for {self.ticker} on {self.date}.")
        return value


@dataclass(frozen=True)
class Action:
    ticker: str
    date: date
    action: str
    value: float | None = None
    contraticker: str | None = None
    reason: str = ""
    contraname: str = ""
    timing: str = "source"
    spinoff_before_split: bool = False


@dataclass
class RebalancePlan:
    decision_date: date
    targets: dict[str, Decimal]
    priority: list[str]
    weights: dict[str, float]
    quotes: dict[str, Bar] = field(default_factory=dict)
    exit_reasons: dict[str, str] = field(default_factory=dict)
    position_limit: int | None = None
    entry_reason: str = "rebalance"


@dataclass
class Portfolio:
    cash: Decimal
    positions: dict[str, Decimal]

    def equity(self, bars: dict[str, Bar]) -> Decimal:
        result = self.cash
        for ticker, quantity in self.positions.items():
            if quantity:
                if ticker not in bars:
                    raise BacktestDataError(f"Missing held price for {ticker}; no last-price exit or forward fill was assumed.")
                result += quantity * bars[ticker].raw_close
        return result

    def compact(self):
        self.positions = {ticker: value for ticker, value in self.positions.items() if value > 0}

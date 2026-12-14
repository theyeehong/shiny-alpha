from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


def money(value) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("Money and quantities must be finite.")
    return result


@dataclass(frozen=True)
class FeeQuote:
    components: dict[str, Decimal]

    @property
    def total(self):
        return sum(self.components.values(), Decimal(0))


class FeeModel(Protocol):
    def quote(self, side: str, quantity: Decimal, price: Decimal) -> FeeQuote: ...

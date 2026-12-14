"""Configurable current-schedule cost scenario, not a historic broker statement."""

from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from pathlib import Path
import tomllib

from shiny_alpha.execution.fees.base import FeeQuote, money


CENT = Decimal("0.01")


def up(value):
    return value.quantize(CENT, rounding=ROUND_CEILING)


@dataclass(frozen=True)
class MoomooMalaysiaFees:
    commission_rate: float = 0.0003
    platform_usd: float = 0.99
    settlement_per_share: float = 0.003
    settlement_notional_cap: float = 0.01
    sec_sell_rate: float = 0.0000206
    taf_sell_per_share: float = 0.000195
    taf_max_usd: float = 9.79
    cat_per_share: float = 0.000003
    usd_myr: float = 4.50
    stamp_myr_per_1000: float = 1
    stamp_cap_myr: float = 1000
    sst_rate: float = 0.08

    def __post_init__(self):
        values = asdict(self)
        if any(money(value) < 0 for value in values.values()) or self.usd_myr <= 0:
            raise ValueError("Fee inputs must be finite and nonnegative; USD/MYR must be positive.")
        if self.sst_rate > 1 or self.commission_rate > 1:
            raise ValueError("Fee rates must be decimal fractions.")

    @classmethod
    def load(cls, path: Path):
        with path.open("rb") as handle:
            contents = tomllib.load(handle)
        return cls(**contents["fees"]), contents.get("assumptions", {})

    def quote(self, side, quantity, price):
        quantity, price = money(quantity), money(price)
        if side not in {"buy", "sell"} or quantity <= 0 or price <= 0:
            raise ValueError("Quote a positive buy/sell order.")
        notional = quantity * price
        fractional_only = quantity < 1
        commission = Decimal(0) if fractional_only else up(notional * money(self.commission_rate))
        platform = (min(money(self.platform_usd), up(notional * Decimal("0.0099")))
                    if fractional_only else money(self.platform_usd))
        settlement = Decimal(0) if fractional_only else min(
            up(quantity * money(self.settlement_per_share)), notional * money(self.settlement_notional_cap))
        sec = taf = Decimal(0)
        if side == "sell" and not fractional_only:
            if self.sec_sell_rate:
                sec = max(CENT, up(notional * money(self.sec_sell_rate)))
            if self.taf_sell_per_share:
                taf = min(money(self.taf_max_usd), max(CENT, up(quantity * money(self.taf_sell_per_share))))
        fx = money(self.usd_myr)
        stamp_units = (notional * fx / 1000).to_integral_value(rounding=ROUND_CEILING)
        stamp = up(min(stamp_units * money(self.stamp_myr_per_1000), money(self.stamp_cap_myr)) / fx)
        cat = (quantity * money(self.cat_per_share)).quantize(CENT, rounding=ROUND_HALF_UP)
        # SST base/rounding and FX are explicit scenario assumptions in the profile.
        sst = up((commission + platform) * money(self.sst_rate))
        return FeeQuote({"commission": commission, "platform": platform, "settlement": settlement,
                         "sec": sec, "taf": taf, "cat": cat, "stamp": stamp, "sst": sst})

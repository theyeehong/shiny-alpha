"""Observed credit stress as a cash overlay on the yield-curve policy."""

from bisect import bisect_right
from dataclasses import dataclass

from shiny_alpha.data.fred_pipeline import credit_spread_observations
from shiny_alpha.research.macro_regime import percentile, shift_month
from shiny_alpha.research.yield_curve import CashDecision


ASSUMPTIONS = (
    "Credit stress uses BAA minus GS10 in percentage points, reconstructed from the same ALFRED vintage "
    "through the day before the rebalance. Both monthly yields must come from an earlier month.",
    "Credit percentile cutoffs use the previous configured number of consecutive calendar months, "
    "excluding the latest paired observation. At a cutoff the overlay uses the higher cash band.",
    "The final cash target is the higher of the yield-curve and credit targets. If the latest credit spread "
    "is more than two months old or the reference window has a gap, the yield-curve target applies "
    "and the credit-data status is recorded.",
)


@dataclass(frozen=True)
class CombinedCashDecision:
    curve: CashDecision
    credit: dict

    @property
    def cash_target(self):
        credit_target = self.credit.get("credit_spread_cash_target")
        return self.curve.cash_target if credit_target is None else max(self.curve.cash_target, credit_target)

    def ledger(self):
        return {**self.curve.ledger(), **self.credit,
                "yield_curve_cash_target": self.curve.cash_target,
                "cash_target": self.cash_target}


class CreditSpreadCashPolicy:
    def __init__(self, curve, connection, snapshot, config):
        self.curve = curve
        self.connection = connection
        self.parquet = snapshot.parquet
        self.window = config.credit_spread_window_months
        self.percentiles = config.credit_spread_percentiles
        self.targets = config.credit_spread_cash_targets
        self.cache = {}

    def at(self, asof):
        curve = self.curve.at(asof)
        if curve.signal_date not in self.cache:
            self.cache[curve.signal_date] = CombinedCashDecision(curve, self._credit_signal(curve))
        return self.cache[curve.signal_date]

    def _credit_signal(self, curve):
        decision_month = curve.signal_date.replace(day=1)
        rows = credit_spread_observations(self.connection, self.parquet, as_of=curve.cutoff,
                                          before_month=decision_month, window_months=self.window)
        if not rows or rows[-1][0] < shift_month(decision_month, -2):
            return {"credit_spread_status": "missing_or_stale_spread"}
        (month, spread) = rows[-1]
        first = shift_month(month, -self.window)
        history = [value for observed, value in rows[:-1] if observed >= first]
        details = {"credit_spread_month": month, "credit_spread": spread, "credit_spread_history_months": len(history)}
        if len(history) != self.window:
            return {**details, "credit_spread_status": "incomplete_history"}
        thresholds = [percentile(history, fraction) for fraction in self.percentiles]
        band = bisect_right(thresholds, spread)
        return {**details, "credit_spread_status": "ready", "credit_spread_lower_cutoff": thresholds[0],
                "credit_spread_upper_cutoff": thresholds[1], "credit_spread_risk": ("low", "elevated", "high")[band],
                "credit_spread_cash_target": self.targets[band]}

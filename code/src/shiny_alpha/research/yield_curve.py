"""Historical yield-curve cash targets using published Treasury yield vintages."""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, timedelta
from statistics import NormalDist

from shiny_alpha.backtest.models import BacktestDataError
from shiny_alpha.data.fred_pipeline import yield_curve_observation
from shiny_alpha.research.macro_regime import shift_month
from shiny_alpha.strategies.rebalance import month_end_sessions


ASSUMPTIONS = (
    "The yield curve sets the cash target independently of stock ranking and sector eligibility. "
    "Holdings are resized at the next regular open after a month-end decision.",
    "The recession model uses the published 2006 probit coefficients with monthly GS10 minus GS3M in percentage points. "
    "GS3M is a constant-maturity substitute for the original secondary-market bill rate. "
    "Pre-publication decisions are retrospective tests of this calibration.",
    "Use only paired Treasury yield observations from earlier months in the ALFRED vintage through the day before the signal. "
    "The target recession month is 12 months after the observation month.",
    "Cash targets are sizing inputs. Whole-share rounding, prices, costs and concentration caps can affect realized cash. "
    "Uninvested cash earns no interest in this simulation.",
)


def recession_probability(spread):
    return NormalDist().cdf(-0.6045 - 0.7374 * spread)


@dataclass(frozen=True)
class CashDecision:
    signal_date: date
    cutoff: date
    observation_month: date
    spread: float
    probability: float
    risk: str
    cash_target: float

    def ledger(self):
        return {
            "cash_signal_date": self.signal_date,
            "cash_signal_cutoff": self.cutoff,
            "yield_curve_month": self.observation_month,
            "yield_curve_target_month": shift_month(self.observation_month, 12),
            "yield_curve_spread": self.spread,
            "recession_probability": self.probability,
            "recession_risk": self.risk,
            "cash_target": self.cash_target,
        }


class YieldCurveCashPolicy:
    def __init__(self, market, snapshot, config):
        self.connection = market.connection
        self.snapshot = snapshot
        self.cutoffs = config.yield_curve_probability_cutoffs
        self.targets = config.yield_curve_cash_targets
        self.month_ends = month_end_sessions(market.sessions)
        self.cache = {}

    def at(self, asof):
        index = bisect_right(self.month_ends, asof) - 1
        if index < 0:
            raise BacktestDataError("No prior benchmark month-end for the yield-curve cash policy.")
        signal = self.month_ends[index]
        if signal not in self.cache:
            cutoff = signal - timedelta(days=1)
            decision_month = signal.replace(day=1)
            if cutoff > self.snapshot.as_of:
                raise BacktestDataError(f"FRED snapshot ends before {cutoff}. Refresh with shiny-alpha fred-pipeline.")
            observation = yield_curve_observation(self.connection, self.snapshot.parquet, as_of=cutoff,
                                                  before_month=decision_month)
            if observation is None or observation[0] < shift_month(decision_month, -2):
                raise BacktestDataError(f"FRED Treasury yields are missing or stale at {cutoff}.")
            observation_month, long_yield, short_yield = observation
            spread = long_yield - short_yield
            probability = recession_probability(spread)
            band = bisect_right(self.cutoffs, probability)
            risk = ("low", "elevated", "high")[band]
            self.cache[signal] = CashDecision(signal, cutoff, observation_month, spread,
                                             probability, risk, self.targets[band])
        return self.cache[signal]

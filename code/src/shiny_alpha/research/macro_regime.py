"""Point-in-time models and the economic regime rule, independent of equities."""

from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite, sqrt
from statistics import fmean, pstdev

from shiny_alpha.backtest.models import BacktestDataError
from shiny_alpha.data.fred_pipeline import macro_observations
from shiny_alpha.research.arima import (
    ARIMA_MIN_OBSERVATIONS, DEFAULT_INFLATION_ARIMA, DEFAULT_RATE_ARIMA, arima_predict,
)


def shift_month(month, offset):
    year, index = divmod(month.year * 12 + month.month - 1 + offset, 12)
    return date(year, index + 1, 1)


def percentile(values, fraction):
    ordered = sorted(values)
    index = (len(ordered) - 1) * fraction
    lower = int(index)
    return ordered[lower] + (index - lower) * (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower])


def ridge_predict(features, targets, point, penalty):
    """Standardize predictors at fit time and solve the small ridge system."""
    columns = list(zip(*features))
    means = [fmean(col) for col in columns]
    scales = [pstdev(col) or 1.0 for col in columns]
    xs = [tuple((value - mean) / scale for value, mean, scale in zip(row, means, scales))
          for row in features]
    average = fmean(targets)
    y = [value - average for value in targets]
    width = len(point)
    a = [[sum(row[i] * row[j] for row in xs) + (penalty if i == j else 0)
          for j in range(width)] for i in range(width)]
    b = [sum(row[i] * value for row, value in zip(xs, y)) for i in range(width)]
    # Cholesky solve: X'X + penalty*I is positive definite.
    lower = [[0.0] * width for _ in range(width)]
    for i in range(width):
        for j in range(i + 1):
            value = a[i][j] - sum(lower[i][k] * lower[j][k] for k in range(j))
            lower[i][j] = sqrt(value) if i == j else value / lower[j][j]
    forward = [0.0] * width
    coefficients = [0.0] * width
    for i in range(width):
        forward[i] = (b[i] - sum(lower[i][j] * forward[j] for j in range(i))) / lower[i][i]
    for i in reversed(range(width)):
        coefficients[i] = (forward[i] - sum(lower[j][i] * coefficients[j] for j in range(i + 1, width))) / lower[i][i]
    return average + sum(beta * (value - mean) / scale
                         for beta, value, mean, scale in zip(coefficients, point, means, scales))


@dataclass(frozen=True)
class MacroDecision:
    mode: str
    cutoff: date
    rate_month: date
    inflation_month: date
    feature_month: date | None
    target_month: date | None
    rate_value: float
    inflation_value: float
    rate_threshold: float
    inflation_threshold: float
    rate_training_rows: int | None = None
    inflation_training_rows: int | None = None

    @property
    def defensive(self):
        return self.rate_value > self.rate_threshold and self.inflation_value > self.inflation_threshold

    def ledger(self):
        return {"macro_regime": "defensive" if self.defensive else "unrestricted",
                "macro_mode": self.mode, "macro_cutoff": self.cutoff,
                "macro_rate_month": self.rate_month, "macro_inflation_month": self.inflation_month,
                "macro_feature_month": self.feature_month, "macro_target_month": self.target_month,
                "macro_rate_value": self.rate_value, "macro_inflation_value": self.inflation_value,
                "macro_rate_threshold": self.rate_threshold, "macro_inflation_threshold": self.inflation_threshold,
                "macro_rate_training_rows": self.rate_training_rows,
                "macro_inflation_training_rows": self.inflation_training_rows}


def evaluate_regime(rows, decision, *, mode, horizon=3, window=120, quantile=0.75, penalty=1.0,
                    arima_settings=(DEFAULT_RATE_ARIMA, DEFAULT_INFLATION_ARIMA)):
    cutoff = decision - timedelta(days=1)
    decision_month = decision.replace(day=1)
    series = [{month: row[column] for row in rows if (month := row[0]) < decision_month
               and row[column] is not None} for column in (1, 3)]
    latest = [max(values, default=date.min) for values in series]
    if min(latest) < shift_month(decision_month, -3):
        raise BacktestDataError(f"FRED rates or inflation are missing or stale at {cutoff}.")
    thresholds = []
    for values, month in zip(series, latest):
        history = [value for past, value in values.items() if shift_month(month, -window) <= past < month]
        # The complete calendar window must exist. Permit up to two missing
        # source values (e.g. unpublished CPI), with no imputation or extension.
        if len(history) < window - 2 or min(values) > shift_month(month, -window):
            raise BacktestDataError(f"Insufficient published history for the macro percentile at {cutoff}.")
        thresholds.append(percentile(history, quantile))
    if mode == "observed":
        return MacroDecision(mode, cutoff, *latest, None, None,
                             *(values[month] for values, month in zip(series, latest)), *thresholds)
    target = shift_month(decision_month, horizon)
    if mode == "arima":
        forecasts, counts = [], []
        for name, values, month, (order, months) in zip(
            ("fed funds", "inflation"), series, latest, arima_settings, strict=True,
        ):
            history = [values.get(shift_month(month, offset)) for offset in range(1 - months, 1)]
            count = sum(value is not None for value in history)
            if count < ARIMA_MIN_OBSERVATIONS:
                raise BacktestDataError(f"Fewer than {ARIMA_MIN_OBSERVATIONS} published {name} observations for ARIMA at {cutoff}.")
            steps = (target.year - month.year) * 12 + target.month - month.month
            forecast = arima_predict(history, steps, order)
            if not isfinite(forecast):
                raise BacktestDataError(f"ARIMA could not fit the {name} forecast at {cutoff}.")
            forecasts.append(forecast)
            counts.append(count)
        return MacroDecision(mode, cutoff, *latest, None, target, *forecasts, *thresholds, *counts)
    if mode != "ridge":
        raise ValueError(f"Unknown macro regime mode: {mode}.")
    rate, inflation = series
    features = {}
    for month in sorted(rate.keys() & inflation.keys()):
        lag = shift_month(month, -3)
        if lag in rate and lag in inflation:
            features[month] = (rate[month], inflation[month],
                               rate[month] - rate[lag], inflation[month] - inflation[lag])
    anchor = max(features, default=date.min)
    if anchor < shift_month(decision_month, -4):
        raise BacktestDataError(f"FRED data do not support current ridge predictors at {cutoff}.")
    distance = (target.year - anchor.year) * 12 + target.month - anchor.month
    forecasts, counts = [], []
    for values in series:
        xs, ys = [], []
        for month, row in features.items():
            outcome = shift_month(month, distance)
            if outcome in values:
                xs.append(row)
                ys.append(values[outcome])
        if len(ys) < 60:
            raise BacktestDataError(f"Fewer than 60 published outcomes for ridge training at {cutoff}.")
        forecasts.append(ridge_predict(xs, ys, features[anchor], penalty))
        counts.append(len(ys))
    return MacroDecision(mode, cutoff, *latest, anchor, target, *forecasts, *thresholds, *counts)


class MacroRegime:
    def __init__(self, connection, snapshot, config):
        self.connection, self.snapshot, self.config = connection, snapshot, config
        self.cache = {}

    def at(self, decision):
        if decision not in self.cache:
            cutoff = decision - timedelta(days=1)
            if cutoff > self.snapshot.as_of:
                raise BacktestDataError(f"FRED snapshot ends before {cutoff}; refresh with shiny-alpha fred-pipeline.")
            rows = macro_observations(self.connection, self.snapshot.parquet, as_of=cutoff)
            self.cache[decision] = evaluate_regime(rows, decision, mode=self.config.macro_regime,
                horizon=self.config.macro_horizon_months, window=self.config.macro_window_months,
                quantile=self.config.macro_percentile, penalty=self.config.macro_ridge_penalty,
                arima_settings=((self.config.macro_arima_rate_order, self.config.macro_arima_rate_window_months),
                                (self.config.macro_arima_inflation_order, self.config.macro_arima_inflation_window_months)))
        return self.cache[decision]

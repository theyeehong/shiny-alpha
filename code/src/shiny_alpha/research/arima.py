"""Small monthly ARIMA models used in the point-in-time macro filter."""

from math import inf, log
from sys import float_info


ARIMA_ORDERS = ((1, 0, 0), (1, 1, 0), (0, 1, 1), (1, 1, 1))
ARIMA_MIN_OBSERVATIONS = 60
DEFAULT_RATE_ARIMA = ((1, 1, 1), 120)
DEFAULT_INFLATION_ARIMA = ((1, 0, 0), 240)


def _integrated_score(values, phi, theta):
    """Profile innovation variance with level and next expected change as states."""
    loading = phi + theta
    level = values[0]
    change = level_var = covariance = 0.0
    phi_squared = phi * phi
    loading_squared = loading * loading
    change_var = loading_squared / (1 - phi_squared)
    log_variance = squared_errors = 0.0
    observed = 0
    for value in values[1:]:
        level += change
        change *= phi
        level_var, covariance, change_var = (
            level_var + 2 * covariance + change_var + 1,
            phi * (covariance + change_var) + loading,
            phi_squared * change_var + loading_squared,
        )
        if value is None:
            continue
        error = value - level
        gain = covariance / level_var
        change += gain * error
        change_var = max(0.0, change_var - gain * covariance)
        log_variance += log(level_var)
        squared_errors += error * error / level_var
        observed += 1
        level = value
        level_var = covariance = 0.0
    score = observed * log(max(squared_errors / observed, float_info.min)) + log_variance
    return score, level, change


def _stationary_score(first, pairs, phi):
    """Profile the mean and innovation variance of a stationary AR(1)."""
    factor = 1 - phi * phi
    numerator = factor * first
    denominator = factor
    log_variance = -log(factor)
    for previous, current, gap in pairs:
        lag = phi ** gap
        variance = (1 - lag * lag) / factor
        numerator += (1 - lag) * (current - lag * previous) / variance
        denominator += (1 - lag)**2 / variance
        log_variance += log(variance)
    mean = numerator / denominator
    squared_errors = factor * (first - mean)**2
    for previous, current, gap in pairs:
        lag = phi ** gap
        variance = (1 - lag * lag) / factor
        error = (current - mean) - lag * (previous - mean)
        squared_errors += error * error / variance
    count = len(pairs) + 1
    score = count * log(max(squared_errors / count, float_info.min)) + log_variance
    return score, mean


def _grid(center, radius, width):
    limit = 0.999
    start, end = max(-limit, center - radius), min(limit, center + radius)
    step = (end - start) / (width - 1)
    return [start + i * step for i in range(width - 1)] + [end]


def arima_predict(values, steps, order):
    """Fit a supported order and forecast a monthly level, retaining gaps."""
    p, d, q = order
    observed = [(i, value) for i, value in enumerate(values) if value is not None]
    values = values[observed[0][0]:]
    pairs = [(prev, current, j - i) for (i, prev), (j, current) in zip(observed, observed[1:])]
    best_score, best_phi, best_theta = inf, 0.0, 0.0
    prediction = float("nan")
    radius = 0.999
    for width in (25, 11, 11, 11):
        phi_grid = _grid(best_phi, radius, width) if p else (0.0,)
        theta_grid = _grid(best_theta, radius, width) if q else (0.0,)
        for phi in phi_grid:
            for theta in theta_grid:
                if d:
                    score, level, change = _integrated_score(values, phi, theta)
                    forecast = level + change * (1 - phi**steps) / (1 - phi)
                else:
                    score, mean = _stationary_score(values[0], pairs, phi)
                    forecast = mean + phi**steps * (values[-1] - mean)
                if score < best_score:
                    best_score, best_phi, best_theta, prediction = score, phi, theta, forecast
        radius = 2 * radius / (width - 1)
    return prediction

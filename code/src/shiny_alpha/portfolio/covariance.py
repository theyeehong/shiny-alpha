"""Past-only return alignment and sample covariance for portfolio decisions."""

from math import isfinite
from statistics import covariance


DEFAULT_COVARIANCE_SESSIONS = 126
DEFAULT_COVARIANCE_SHRINKAGE = 0.25


def return_histories(context, names, sessions):
    histories = {ticker: {} for ticker in names}
    for row in context.returns_window(names, sessions):
        if row["date"] <= context.asof and isfinite(row["return"]):
            histories[row["ticker"]][row["date"]] = row["return"]
    return histories


def common_dates(histories, names):
    return sorted(set.intersection(*(set(histories[ticker]) for ticker in names)))


def sample_covariance(histories, names, dates):
    aligned = [[histories[ticker][day] for day in dates] for ticker in names]
    return [[covariance(left, right) for right in aligned] for left in aligned]

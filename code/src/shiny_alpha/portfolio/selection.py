"""Select a portfolio from names already ranked and screened by the strategy."""

from itertools import combinations
from math import sqrt

from shiny_alpha.portfolio.covariance import common_dates, return_histories, sample_covariance


SELECTION_METHODS = ("rank", "low_variance")


def select_portfolio(ranked, capacity, context, config):
    if config.selection == "rank":
        return ranked[:capacity], {}, {}

    shortlist = ranked[:config.selection_pool_size]
    signal_ranks = {item.ticker: rank for rank, item in enumerate(shortlist, 1)}
    metadata = {"selection": config.selection, "selection_pool_count": len(shortlist)}
    if len(shortlist) <= capacity:
        metadata["selection_status"] = "ranked_shortlist_fits"
        return shortlist, signal_ranks, metadata

    names = list(signal_ranks)
    sessions = config.covariance_sessions
    histories = return_histories(context, names, sessions)
    eligible = [ticker for ticker in names if len(histories[ticker]) >= sessions]
    metadata["selection_history_count"] = len(eligible)
    if len(eligible) < capacity:
        metadata["selection_status"] = "ranked_incomplete_history"
        return ranked[:capacity], signal_ranks, metadata
    dates = common_dates(histories, eligible)
    if len(dates) < sessions:
        metadata["selection_status"] = "ranked_incomplete_history"
        return ranked[:capacity], signal_ranks, metadata

    sample = sample_covariance(histories, eligible, dates[-sessions:])
    variances = [row[i] for i, row in enumerate(sample)]
    # Shrink off-diagonal covariances toward zero. Keeping each stock's original
    # variance makes shrinkage meaningful when every subset has the same size.
    cross_terms = [[2 * (1 - config.covariance_shrinkage) * value for value in row] for row in sample]
    original_ranks = [signal_ranks[ticker] for ticker in eligible]

    def variance_sum(group):
        return (sum(variances[i] for i in group)
                + sum(cross_terms[i][j] for i, j in combinations(group, 2)))

    winner = min(combinations(range(len(eligible)), capacity),
                 key=lambda group: (variance_sum(group), sum(original_ranks[i] for i in group), group))
    metadata.update(selection_status="low_variance",
                    selection_estimated_volatility=sqrt(max(0, variance_sum(winner)) * 252) / capacity)
    by_ticker = {item.ticker: item for item in shortlist}
    return [by_ticker[eligible[index]] for index in winner], signal_ranks, metadata

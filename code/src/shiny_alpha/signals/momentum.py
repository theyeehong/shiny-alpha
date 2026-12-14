"""Calendar-month momentum; the market adapter enforces the decision cutoff."""

from dataclasses import replace
from itertools import groupby

from shiny_alpha.signals.base import Candidate


class MomentumSignal:
    def __init__(self, config):
        self.config = config

    def candidates(self, market, asof):
        result = [Candidate(**record) for record in market.momentum_features(asof, self.config)]
        return sorted(result, key=lambda item: (-item.score, item.security_id, item.ticker))


class CompositeMomentumSignal:
    """Combine cross-sectional percentile ranks inside the decision-date universe."""

    def __init__(self, config, market=None):
        self._batched = None
        if config.indicator_backend == "cpu":
            self._windows = [replace(config, strategy="momentum", lookback_months=months)
                             for months in config.momentum_lookbacks]
        else:
            from shiny_alpha.signals.batched_momentum import BatchedMomentumSignal
            self._batched = BatchedMomentumSignal(config, market)
            self.device, self.simulated = self._batched.device, self._batched.simulated

    def _candidate_scores(self, market, asof):
        if self._batched is not None:
            yield from self._batched.candidate_scores(asof)
            return
        windows = []
        for config in self._windows:
            candidates = [Candidate(**row) for row in market.momentum_features(asof, config)]
            windows.append({(item.security_id, item.ticker): item for item in candidates})
        complete = set.intersection(*(set(window) for window in windows))
        for key in complete:
            yield windows[0][key], tuple(window[key].score for window in windows)

    def candidates(self, market, asof):
        return self.rank_in_universe(market, asof, None)

    def rank_in_universe(self, market, asof, security_ids):
        pairs = [(item, returns) for item, returns in self._candidate_scores(market, asof)
                 if security_ids is None or item.security_id in security_ids]
        if len(pairs) <= 1:
            return [replace(item, score=0.5) for item, _ in pairs]

        period_count = len(pairs[0][1])
        rank_sums = [0] * len(pairs)
        for period in range(period_count):
            def score(index):
                return pairs[index][1][period]

            ordered = sorted(range(len(pairs)), key=score)
            offset = 0
            for _, group in groupby(ordered, key=score):
                tied = list(group)
                # Twice the average zero-based rank is integral, including ties.
                doubled_rank = 2 * offset + len(tied) - 1
                for index in tied:
                    rank_sums[index] += doubled_rank
                offset += len(tied)
        scale = 2 * (len(pairs) - 1) * period_count
        entries = [replace(item, score=rank_sum / scale)
                   for (item, _), rank_sum in zip(pairs, rank_sums)]
        return sorted(entries, key=lambda item: (-item.score, item.security_id, item.ticker))

"""Rank companies by trailing common earnings relative to market cap."""

from shiny_alpha.signals.base import Candidate


class ValueSignal:
    def __init__(self, config):
        self.config = config

    def candidates(self, market, asof):
        ranked = (Candidate(**record) for record in market.value_features(asof, self.config))
        return sorted(ranked, key=lambda item: (-item.score, item.security_id, item.ticker))

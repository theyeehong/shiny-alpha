"""Cross-sectional reversal ranks the weakest recent returns first."""

from shiny_alpha.signals.base import Candidate


class ReversalSignal:
    def __init__(self, config):
        self.config = config

    def candidates(self, market, asof):
        ranked = []
        for record in market.reversal_features(asof, self.config):
            values = {**record, "score": -record["score"]}
            ranked.append(Candidate(**values))
        return sorted(ranked, key=lambda item: (-item.score, item.security_id, item.ticker))

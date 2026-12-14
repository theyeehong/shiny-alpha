from shiny_alpha.portfolio.construction.base import capped_weights


class EqualWeight:
    def __init__(self, max_weight=0.10):
        self.max_weight = max_weight

    def weights(self, candidates, context):
        return capped_weights({item.ticker: 1.0 for item in candidates}, self.max_weight)

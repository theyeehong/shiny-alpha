from shiny_alpha.portfolio.construction.base import capped_weights


class InverseVolatility:
    def __init__(self, max_weight=0.10):
        self.max_weight = max_weight

    def weights(self, candidates, context):
        if any(item.volatility <= 0 for item in candidates):
            raise ValueError("Inverse volatility needs positive historical volatility for every selected security.")
        return capped_weights({item.ticker: 1.0 / item.volatility for item in candidates}, self.max_weight)

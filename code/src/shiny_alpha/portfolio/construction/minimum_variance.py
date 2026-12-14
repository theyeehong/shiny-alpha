"""Long-only minimum variance for the stocks already selected by a strategy."""

from math import fsum

from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.portfolio.covariance import (
    DEFAULT_COVARIANCE_SESSIONS, DEFAULT_COVARIANCE_SHRINKAGE,
    common_dates, return_histories, sample_covariance,
)


def _minimum_variance(matrix, cap):
    """Minimize variance on the capped simplex by exact two-weight updates."""
    count = len(matrix)
    weights = [1 / count] * count
    tolerance = 1e-11
    for _ in range(10_000):
        # The derivative of half the variance with respect to each weight.
        gradient = [fsum(value * weight for value, weight in zip(row, weights)) for row in matrix]
        donor = max((i for i, weight in enumerate(weights) if weight > tolerance), key=gradient.__getitem__)
        recipient = min((i for i, weight in enumerate(weights) if weight < cap - tolerance),
                        key=gradient.__getitem__)
        improvement = gradient[donor] - gradient[recipient]
        if improvement <= tolerance:
            return weights
        curvature = matrix[donor][donor] + matrix[recipient][recipient] - 2 * matrix[donor][recipient]
        transfer = min(improvement / curvature, weights[donor], cap - weights[recipient])
        weights[donor] -= transfer
        weights[recipient] += transfer
    raise ValueError("Minimum-variance allocation did not converge.")


class MinimumVariance:
    def __init__(self, max_weight, sessions=DEFAULT_COVARIANCE_SESSIONS, shrinkage=DEFAULT_COVARIANCE_SHRINKAGE):
        self.max_weight, self.sessions, self.shrinkage = max_weight, sessions, shrinkage
        self.decision_metadata = {}

    def _record(self, status, rows=None):
        self.decision_metadata = {"allocation_status": status, "allocation_covariance_rows": rows}

    def weights(self, candidates, context):
        names = [item.ticker for item in candidates]
        equal = EqualWeight(self.max_weight)
        if len(names) <= 1:
            self._record("single_position" if names else "no_candidates")
            return equal.weights(candidates, context)
        if len(names) * (self.max_weight - 1e-11) <= 1:
            self._record("position_cap")
            return equal.weights(candidates, context)

        histories = return_histories(context, names, self.sessions)
        common = common_dates(histories, names)
        if len(common) < self.sessions:
            self._record("equal_weight_incomplete_history", len(common))
            return equal.weights(candidates, context)

        sample = sample_covariance(histories, names, common[-self.sessions:])
        scale = fsum(sample[i][i] for i in range(len(names))) / len(names)
        if scale == 0:
            self._record("equal_weight_flat_history", self.sessions)
            return equal.weights(candidates, context)
        # Scale the mean variance to one, then shrink toward the identity.
        # This dampens estimated cross-stock covariances and makes the matrix positive definite.
        matrix = [[(1 - self.shrinkage) * value / scale + (self.shrinkage if i == j else 0)
                   for j, value in enumerate(row)] for i, row in enumerate(sample)]
        weights = _minimum_variance(matrix, self.max_weight)
        self._record("minimum_variance", self.sessions)
        return dict(zip(names, weights))

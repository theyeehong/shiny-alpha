from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.portfolio.construction.inverse_volatility import InverseVolatility
from shiny_alpha.portfolio.construction.minimum_variance import MinimumVariance


_ALLOCATORS = {
    "equal_weight": EqualWeight,
    "inverse_volatility": InverseVolatility,
    "minimum_variance": MinimumVariance,
}


def allocation_names():
    return tuple(_ALLOCATORS)


def constructor(name: str, max_weight: float, **settings):
    try:
        return _ALLOCATORS[name](max_weight, **settings)
    except KeyError:
        raise ValueError("Unknown allocation method.") from None


def configured_constructor(config):
    settings = {}
    if config.allocation == "minimum_variance":
        settings.update(sessions=config.covariance_sessions, shrinkage=config.covariance_shrinkage)
    return constructor(config.allocation, config.max_weight, **settings)

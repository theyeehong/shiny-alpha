"""Declared provider units, kept separate from strategy and price inference."""


def dividend_basis_for_provider(provider):
    # Sharadar ACTIONTYPES/dividend explicitly defines split-adjusted values.
    # Unknown providers retain conservative statistical auto-detection.
    return {"sharadar_direct": "split_adjusted"}.get(provider)

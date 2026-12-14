"""Apply macro sector eligibility independently of a stock selection strategy."""

from bisect import bisect_right
from dataclasses import replace

from shiny_alpha.backtest.models import BacktestDataError
from shiny_alpha.strategies.rebalance import month_end_sessions


DEFENSIVE_SECTORS = frozenset({
    "consumer defensive", "consumer staples", "healthcare", "health care", "utilities",
})
ASSUMPTIONS = (
    "Macro policy updates at the last benchmark session of each month using ALFRED vintages through the previous calendar day.",
    "A defensive regime requires both rates and headline inflation to exceed separate rolling percentiles. High but falling values still qualify.",
    "Defensive sectors are Consumer Defensive (Staples), Healthcare and Utilities. Missing or conflicting classifications are ineligible only in defensive regimes.",
    "Sector classifications come from the Sharadar snapshot. Historical sector changes are not reconstructed; this limitation can bias historical selections.",
    "Strategy decisions use the latest monthly regime. Regular rebalances drop ineligible targets; strategies with daily exit rules submit sells for newly ineligible holdings for the next open.",
)


def defensive_ids(market):
    if "sector" not in market.catalog.types.get("tickers", {}):
        raise BacktestDataError("Macro sector filtering requires the sector column in Sharadar tickers.")
    rows = market.connection.execute("""
        SELECT t.permaticker FROM tickers t
        WHERE LOWER(TRIM(t."table")) IN ('stocks', 'sep') AND t.permaticker IS NOT NULL
        GROUP BY t.permaticker
        HAVING COUNT(DISTINCT NULLIF(LOWER(TRIM(t.sector)), '')) = 1
           AND MIN(NULLIF(LOWER(TRIM(t.sector)), '')) IN (?, ?, ?, ?, ?)
        """, sorted(DEFENSIVE_SECTORS)).fetchall()
    ids = frozenset(str(row[0]) for row in rows)
    if not ids:
        raise BacktestDataError("No unambiguous defensive sector identities in the Sharadar snapshot.")
    return ids


class MacroSectorFilter:
    def __init__(self, market, regime):
        self.regime, self.ids = regime, defensive_ids(market)
        self.month_ends = month_end_sessions(market.sessions)

    def apply(self, selection, asof):
        index = bisect_right(self.month_ends, asof) - 1
        if index < 0:
            raise BacktestDataError("No prior benchmark month-end for the macro regime.")
        month_end = self.month_ends[index]
        decision = self.regime.at(month_end)
        metadata = {"macro_decision_date": month_end, **decision.ledger()}
        if not decision.defensive:
            return selection, metadata, None
        ids = self.ids if selection.security_ids is None else self.ids & selection.security_ids
        return replace(selection, security_ids=ids), metadata, self.ids

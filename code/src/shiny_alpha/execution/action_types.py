"""Explicit source-unit contracts; no guessed currency conversion or consideration."""

from dataclasses import replace
from decimal import Decimal

from shiny_alpha.backtest.models import BacktestDataError


EXACT_ALIASES = {
    "acquisitioncashusd": "acquisitioncash",
    "acquisitioncommon": "acquisitionstock",
    "acquisitionpreferred": "acquisitionstock",
    "acquisitionwarrant": "acquisitionstock",
    "acquisitionspecial": "acquisitionstock",
    "mergerfrom": "acquisitionof",
    "mergerto": "acquisitionby",
    "bankruptcyliquidation": "delisted",
    "regulatorydelisting": "delisted",
    "voluntarydelisting": "delisted",
}
LEGACY_KINDS = {"split", "dividend", "acquisitioncash", "acquisitionstock", "spunofffrom",
                "acquisitionby", "acquisitionof", "spinoff", "spinoffdividend", "adrratiosplit", "initiated",
                "spacmerger", "spacunitseparation", "equitycancellation"}


def supported_source_action(action):
    return (action in LEGACY_KINDS or action in EXACT_ALIASES or
            action.startswith(("tickerchange", "namechange", "sicchange", "exchange", "listed", "delisted", "relation")))


def canonical_actions(actions):
    """Normalize documented exact receipts and metadata; reject overlapping packages.

    One identical legacy/native-USD or legacy/common leg is treated as duplicate
    coverage. Different or multi-leg overlapping packages require review rather
    than adding both. Preferred and warrants retain their actual receiving ticker;
    missing/unpriced receiving instruments are still rejected by the engine.
    """
    actions = list(actions)
    if any(item.timing not in {"source", "effective"} for item in actions):
        raise BacktestDataError("Unknown corporate-action timing contract.")
    suppressed = set()
    for old, new in (("acquisitioncash", "acquisitioncashusd"), ("acquisitionstock", "acquisitioncommon")):
        groups = {(item.ticker, item.date) for item in actions if item.action in {old, new}}
        for ticker, day in groups:
            a = [(i, item) for i, item in enumerate(actions) if item.ticker == ticker and item.date == day and item.action == old]
            b = [item for item in actions if item.ticker == ticker and item.date == day and item.action == new]
            if a and b:
                if (len(a) != 1 or len(b) != 1 or a[0][1].contraticker != b[0].contraticker
                        or Decimal(str(a[0][1].value)) != Decimal(str(b[0].value))):
                    raise BacktestDataError(f"Overlapping legacy/exact acquisition legs for {ticker} on {day}; reconcile the package before settlement.")
                suppressed.add(a[0][0])
    result, receipt_keys = [], set()
    for index, item in enumerate(actions):
        if index in suppressed:
            continue
        kind = EXACT_ALIASES.get(item.action, item.action)
        if kind != item.action:
            reason = f"Source action {item.action}; exact native listing-unit receipt or relationship marker. {item.reason}".strip()
            item = replace(item, action=kind, reason=reason)
        if kind in {"acquisitioncash", "acquisitionstock"}:
            key = (item.ticker, item.date, kind, item.value, item.contraticker)
            if key in receipt_keys:
                raise BacktestDataError(f"Ambiguous duplicate receipt for {item.ticker} on {item.date}; review the listing-unit package.")
            receipt_keys.add(key)
        result.append(item)
    return result

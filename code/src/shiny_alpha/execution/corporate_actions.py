"""Conservative event accounting; unsupported held events stop a research run."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import math
import tomllib

from shiny_alpha.backtest.models import Action, BacktestDataError
from shiny_alpha.execution.fees.base import money
from shiny_alpha.execution.action_types import canonical_actions, supported_source_action
from shiny_alpha.execution.settlement_reviews import metadata_action
from shiny_alpha.execution.fx import CASH_CURRENCIES


ACQUISITION_RELATIONSHIPS = frozenset({"acquisitionby", "acquisitionof"})
SPINOFF_ACTIONS = frozenset({"spinoff", "spinoffdividend"})
TARGET_TERMINAL_ACTIONS = frozenset({
    "acquisitionby", "acquisitioncash", "acquisitionstock",
    "acquisitionelectcash", "acquisitionelectstock",
})


@dataclass(frozen=True)
class SpinoffReceipt:
    ticker: str
    child: str
    date: date
    parent_quantity: Decimal
    child_quantity: Decimal
    value_per_parent: Decimal


def _credit_stock_receipt(portfolio, plan, child, received):
    portfolio.positions[child] = portfolio.positions.get(child, Decimal(0)) + received
    if plan:
        # A plan frozen before the distribution must not silently sell newly
        # received shares. Keep the receipt until the next decision; any order
        # already planned for the child's pre-existing holding keeps its delta.
        plan.targets[child] = plan.targets.get(child, Decimal(0)) + received


def is_last_trade_terminal(action: str) -> bool:
    """Provider terminal dates are the target's last trade date, not opening effect dates."""
    return (action in TARGET_TERMINAL_ACTIONS or action in CASH_CURRENCIES
            or action in {'acquisitionalternativecommon','acquisitionalternativewarrant'} or action.startswith("delisted"))


def opening_source_events(market, previous_day, day, tickers):
    """Route terminal events once, at the next session; keep ex-date actions unchanged.

    Fetch the prior session inclusively for last-trade records. Dividends/splits
    retain the original (previous_day, day] window so they are not applied twice.
    Recipient events are fetched too, allowing the linked-economic-event guard
    to catch ordering ambiguities instead of silently losing a recipient split.
    """
    tickers = set(tickers)
    lower = previous_day - timedelta(days=1)

    def eligible(events):
        return [item for item in events if
                (previous_day <= item.date < day if is_last_trade_terminal(item.action) and item.timing != "effective"
                 else previous_day < item.date <= day)]

    result = eligible(canonical_actions(market.actions(lower, day, tickers)))
    if hasattr(market,'fx'):
        result=canonical_actions(market.fx.resolve(result))
    recipients = {item.contraticker for item in result
                  if item.action in {"acquisitionstock", "spinoff"} and item.contraticker}
    additional = recipients - tickers
    if additional:
        extra=eligible(canonical_actions(market.actions(lower, day, additional)))
        if hasattr(market,'fx'):
            extra=canonical_actions(market.fx.resolve(extra))
        result.extend(extra)
    return result, tickers | recipients


def load_outcome_overrides(path: Path | None) -> list[Action]:
    if path is None:
        return []
    if path.suffix.lower() != ".toml":
        raise ValueError("Outcome overrides must be a TOML file.")
    with path.open("rb") as handle:
        records = tomllib.load(handle).get("events", [])
    result, seen = [], set()
    for record in records:
        day = record["date"]
        day = date.fromisoformat(day) if isinstance(day, str) else day
        ticker, reason = record["ticker"].strip(), record["reason"].strip()
        value = money(record["net_cash_per_share"])
        if value < 0 or not ticker or not reason or (ticker, day) in seen:
            raise ValueError("Overrides require a unique ticker/date, nonnegative net cash and a researched source/reason.")
        seen.add((ticker, day))
        result.append(Action(ticker, day, "manual_cash_exit", float(value), reason=reason))
    return result


def before_open(portfolio, plan, actions, day, emit, *, spinoff_receipts=None):
    actions = canonical_actions(actions)
    grouped = defaultdict(list)
    for item in actions:
        grouped[item.ticker].append(item)
    split_ratios, entitlements = {}, {}
    closed = set()
    for ticker, events in grouped.items():
        held = portfolio.positions.get(ticker, Decimal(0))
        wanted = plan.targets.get(ticker, Decimal(0)) if plan else Decimal(0)
        terminal = [item for item in events if is_last_trade_terminal(item.action)
                    or item.action == "manual_cash_exit"]
        if not held and not wanted:
            continue
        cancellations = [item for item in events if item.action == "equitycancellation"] if not any(item.action=='manual_cash_exit' for item in events) else []
        if cancellations:
            if (len(cancellations) != 1 or cancellations[0].value != 1
                    or cancellations[0].contraticker not in {None, "", "N/A"}
                    or any(item.action!='equitycancellation' and not metadata_action(item.action) for item in events)):
                raise BacktestDataError(f"Conflicting or invalid no-consideration cancellation for {ticker} on {day}.")
            cancelled = cancellations[0]
            portfolio.positions[ticker] = Decimal(0)
            if plan:
                plan.targets[ticker] = Decimal(0)
            closed.add(ticker)
            emit("actions", {"date":day,"event_date":cancelled.date,"ticker":ticker,"action":"equitycancellation",
                "quantity":held,"new_quantity":0,"cash":0,"reason":"Verified legal cancellation for no consideration; no creditor replacement equity credited. " + cancelled.reason})
            continue
        overrides = [item for item in events if item.action == "manual_cash_exit"]
        if overrides:
            if len(overrides) != 1:
                raise BacktestDataError(f"Multiple terminal overrides in one session for {ticker}.")
            outcome = overrides[0]
            proceeds = held * money(outcome.value)
            portfolio.cash += proceeds
            portfolio.positions[ticker] = Decimal(0)
            if plan:
                plan.targets[ticker] = Decimal(0)
            closed.add(ticker)
            emit("actions", {"date": day, "event_date": outcome.date, "ticker": ticker,
                             "action": "manual_cash_exit", "quantity": held, "cash": proceeds, "reason": outcome.reason})
            continue
        unsupported = [item.action for item in events if not supported_source_action(item.action)]
        if held and unsupported:
            raise BacktestDataError(f"Unsupported held action for {ticker} on {day}: {', '.join(sorted(set(unsupported)))}. Review the event; no cash equivalent was invented.")
        for item in events:
            if item.action in {"spacmerger", "spacunitseparation"} and held:
                emit("actions", {"date":day,"event_date":item.date,"ticker":ticker,"action":item.action,
                    "quantity":held,"cash":0,"reason":"Current common listing metadata only. Does not convert prior SPAC units or imply warrant receipts; actual listing-unit changes still require validated actions."})
            if item.action == "adrratiosplit" and held:
                if item.value is None or not math.isfinite(item.value) or item.value <= 0:
                    raise BacktestDataError(f"Invalid ADR-ratio metadata for {ticker} on {day}.")
                emit("actions", {"date": day, "event_date": item.date, "ticker": ticker,
                    "action": "adrratiosplit", "quantity": held, "ratio": item.value, "cash": 0,
                    "reason": "Sharefactor/underlying-share ratio metadata only; no listing-unit share multiplication. A separate listing-unit split must reconcile with source price factors. " + item.reason})
            if held and item.action in ACQUISITION_RELATIONSHIPS:
                emit("actions", {"date": day, "event_date": item.date, "ticker": ticker,
                                 "action": item.action, "quantity": held, "new_ticker": item.contraticker,
                                 "cash": 0, "reason": f"Relationship only; source value {item.value} is market capitalization in USD millions, not per-share proceeds."})
        split_events = [item for item in events if item.action == "split"]
        ratio = Decimal(1)
        for item in split_events:
            value = money(item.value)
            if value <= 0:
                raise BacktestDataError(f"Invalid split ratio for {ticker}.")
            ratio *= value
        spin_events = [item for item in events if item.action in SPINOFF_ACTIONS]
        if held and spin_events:
            reviewed = (len(split_events) == 1 and len(spin_events) == 2
                        and all(item.date == day and item.spinoff_before_split
                                for item in split_events + spin_events))
            if terminal or (ratio != 1 and not reviewed):
                raise BacktestDataError(f"Spinoff combined with a split or terminal event for {ticker}; explicit ordering is required.")
            pairs = defaultdict(dict)
            for item in spin_events:
                if item.date != day:
                    raise BacktestDataError(f"Non-session spinoff date for {ticker}; explicit entitlement timing is required.")
                if not item.contraticker or item.contraticker in {ticker, "N/A"}:
                    raise BacktestDataError(f"Spinoff for {ticker} needs a distinct receiving security.")
                pair = pairs[item.contraticker]
                if item.action in pair:
                    raise BacktestDataError(f"Duplicate spinoff ratio/valuation for {ticker} and {item.contraticker}.")
                if item.value is None or not math.isfinite(item.value) or item.value <= 0:
                    raise BacktestDataError(f"Spinoff ratio/valuation for {ticker} must be finite and positive.")
                pair[item.action] = item
            for child, pair in pairs.items():
                if set(pair) != SPINOFF_ACTIONS:
                    raise BacktestDataError(f"Unpaired spinoff ratio/valuation for {ticker} and {child}; no cash substitute was invented.")
                if any(event.action in {"split", "dividend", "manual_cash_exit"} | SPINOFF_ACTIONS
                       or is_last_trade_terminal(event.action) for event in grouped.get(child, [])):
                    raise BacktestDataError("Same-session linked spinoff actions need explicit ordering/consideration handling.")
                source_ratio, valuation = pair["spinoff"], pair["spinoffdividend"]
                received = held * money(source_ratio.value)
                _credit_stock_receipt(portfolio, plan, child, received)
                if spinoff_receipts is not None:
                    spinoff_receipts.append(SpinoffReceipt(ticker, child, day, held, received, money(valuation.value)))
                emit("actions", {"date": day, "event_date": source_ratio.date, "ticker": ticker,
                    "action": "spinoff", "quantity": held, "ratio": source_ratio.value,
                    "new_ticker": child, "new_quantity": received, "cash": 0, "basis": "source_raw_share_ratio",
                    "reason": ("Stock distribution to entering holders. Fractional child shares retained. "
                               + source_ratio.reason).strip()})
                emit("actions", {"date": day, "event_date": valuation.date, "ticker": ticker,
                    "action": "spinoffdividend", "quantity": held, "new_ticker": child, "cash": 0,
                    "basis": "noncash_source_valuation",
                    "reason": f"Source valuation {valuation.value} USD per source parent share. The adjustment check resolves the price units. No cash credited."})
        # A reviewed ordered bundle credits the child on entering parent
        # shares first. Only the parent position and parent target then split.
        if ratio != 1:
            portfolio.positions[ticker] = held * ratio
            if plan and ticker in plan.targets:
                plan.targets[ticker] *= ratio
            emit("actions", {"date": day, "ticker": ticker, "action": "split", "quantity": held,
                             "ratio": ratio, "new_quantity": held * ratio, "cash": 0,
                             "reason": "; ".join(item.reason for item in split_events if item.reason)})
        split_ratios[ticker] = float(ratio)
        held = portfolio.positions.get(ticker, Decimal(0))
        dividends = [item for item in events if item.action == "dividend"]
        if held and dividends:
            if any(item.date != day for item in dividends):
                raise BacktestDataError(f"Non-session dividend date for {ticker}; establish payment/entitlement handling explicitly.")
            value = sum((money(item.value) for item in dividends), Decimal(0))
            if value < 0:
                raise BacktestDataError(f"Negative cash dividend for {ticker}.")
            entitlements[ticker] = (held, float(value))
        if terminal:
            if not held:
                if plan:
                    plan.targets[ticker] = Decimal(0)
                closed.add(ticker)
                continue
            cash_events = [item for item in events if item.action == "acquisitioncash"]
            stock_events = [item for item in events if item.action == "acquisitionstock"]
            if held and not cash_events and not stock_events:
                raise BacktestDataError(f"Unresolved delisting/outcome for held {ticker} on {day}. Supply a sourced net-cash override; no last-known-price liquidation was assumed.")
            for item in cash_events:
                amount = money(item.value)
                if amount < 0:
                    raise BacktestDataError("Negative acquisition cash consideration.")
                proceeds = held * amount
                portfolio.cash += proceeds
                emit("actions", {"date": day, "event_date": item.date, "ticker": ticker,
                                 "action": item.action, "quantity": held, "cash": proceeds, "reason": item.reason})
            for item in stock_events:
                if not item.contraticker or money(item.value) <= 0:
                    raise BacktestDataError("Acquisition stock consideration needs a positive ratio and counterparty ticker.")
                if item.contraticker == ticker or any(
                    event.action in {"split", "dividend", "manual_cash_exit"} | SPINOFF_ACTIONS or is_last_trade_terminal(event.action)
                    for event in grouped.get(item.contraticker, [])
                ):
                    raise BacktestDataError("Same-session linked corporate actions need explicit ordering/consideration handling.")
                received = held * money(item.value)
                _credit_stock_receipt(portfolio, plan, item.contraticker, received)
                emit("actions", {"date": day, "event_date": item.date, "ticker": ticker, "action": item.action,
                                 "quantity": held, "new_ticker": item.contraticker, "new_quantity": received, "cash": 0, "reason": item.reason})
            portfolio.positions[ticker] = Decimal(0)
            if plan:
                plan.targets[ticker] = Decimal(0)
            closed.add(ticker)
    portfolio.compact()
    return split_ratios, entitlements, closed


def distribution_per_raw_share(previous, current):
    if previous is None or current is None or not previous.closeadj or not current.closeadj:
        raise BacktestDataError("Dividend unit validation needs adjacent held price observations.")
    values = (previous.closeadj, current.closeadj, previous.close, current.close)
    if any(value is None or not math.isfinite(value) or value <= 0 for value in values):
        raise BacktestDataError("Unusable adjusted prices for distribution validation.")
    adjusted_amount = current.closeadj / previous.closeadj * previous.close - current.close
    return adjusted_amount * current.factor


def _source_price_bounds(values, price_tick):
    """Common nearest-tick intervals for the split and distribution checks."""
    if not math.isfinite(price_tick) or price_tick <= 0:
        raise ValueError("Source price rounding increment must be finite and positive.")
    half = price_tick / 2
    if any(not math.isfinite(value) or value <= half for value in values):
        raise BacktestDataError("Source price precision is insufficient to bound price adjustments.")
    return [(value - half, value + half) for value in values]


def split_ratio_bounds(previous, current, price_tick):
    """Bound (previous raw / close) / (current raw / close).

    This validates the supplied split ratio; it never infers share changes.
    Both raw and split-adjusted prices have the configured source precision.
    """
    previous.factor
    current.factor
    pr, pc, cr, cc = _source_price_bounds(
        (previous.closeunadj, previous.close, current.closeunadj, current.close), price_tick)
    lower = pr[0] * cc[0] / (pc[1] * cr[1])
    upper = pr[1] * cc[1] / (pc[0] * cr[0])
    if not math.isfinite(lower) or not math.isfinite(upper):
        raise BacktestDataError("Unusable source price precision bounds.")
    return lower, upper


def distribution_bounds_per_raw_share(previous, current, price_tick):
    """Bound the same implied distribution using nearest-tick source rounding.

    For P=previous close, A=previous adjusted close, C=current close,
    B=current adjusted close and R=current raw close, the expression is
    R * (B*P/(A*C) - 1). Every input is allowed half a source tick of
    rounding error. Keeping C in the denominator preserves its correlation
    with the raw/split adjustment factor; four independent price intervals
    and R's interval give a conservative bound without fabricating cash.
    """
    distribution_per_raw_share(previous, current)  # Validate all source prices.
    p, a, c, b, r = _source_price_bounds(
        (previous.close, previous.closeadj, current.close, current.closeadj, current.closeunadj), price_tick)
    low = b[0] * p[0] / (a[1] * c[1]) - 1
    high = b[1] * p[1] / (a[0] * c[0]) - 1
    products = [raw * bound for raw in r for bound in (low, high)]
    lower, upper = min(products), max(products)
    if not math.isfinite(lower) or not math.isfinite(upper):
        raise BacktestDataError("Unusable source price precision bounds.")
    return lower, upper


def _dividend_amounts(value, factor, source_basis):
    options = ((value, "raw_validated"), (value * factor, "split_adjusted_validated"))
    if source_basis is None:
        return options
    if source_basis not in {"raw", "split_adjusted"}:
        raise ValueError("Unknown declared source dividend basis.")
    return tuple(option for option in options if option[1] == source_basis + "_validated")


def validate_spinoff_receipts(receipts, previous_bars, current_bars, dividends, config, day, emit, *,
                              source_basis=None):
    """Reconcile noncash source values to parent adjustments, never to cash.

    A source's distribution valuation need not equal the child's closing mark:
    intraday market returns can change that value. Receiving shares require an
    actual same-session raw price; they are never replaced with source cash.
    """
    values = defaultdict(float)
    for receipt in receipts:
        child_bar = current_bars.get(receipt.child)
        if child_bar is None:
            raise BacktestDataError(f"Missing spinoff receiving price for {receipt.child} on {day}; no valuation cash substitute was assumed.")
        child_bar.raw_close
        values[receipt.ticker] += float(receipt.value_per_parent)
    for ticker, source_value in values.items():
        previous, current = previous_bars.get(ticker), current_bars.get(ticker)
        expected = distribution_per_raw_share(previous, current)
        lower, upper = distribution_bounds_per_raw_share(previous, current, config.source_price_tick)
        cash_options = (0.0,)
        auto_cash = ticker in dividends and config.dividend_basis == "auto"
        if ticker in dividends:
            cash_options = tuple(amount for amount, _ in _dividend_amounts(
                dividends[ticker][1], current.factor,
                source_basis if auto_cash else config.dividend_basis,
            ))
        # Compare both source conventions against the same parent-price bounds.
        # Only the valuation is converted. The distribution ratio is a share count.
        candidates = ((source_value, "raw"),
                      (source_value * current.factor, "split_adjusted"))
        viable = []
        for value, basis in candidates:
            tolerance = max(.02, abs(expected - value if auto_cash else expected) * .05)
            for cash in cash_options:
                total = value + cash
                gap = max(lower - total, total - upper, 0)
                if gap <= tolerance:
                    viable.append((value, basis, tolerance))
                    break
        if not viable:
            raise BacktestDataError(
                f"Spinoff valuation/adjustment mismatch for {ticker} on {day}: "
                f"source {source_value:.9g}, split-adjusted conversion {candidates[1][0]:.9g}, "
                f"implied total distribution {expected:.9g} USD per raw parent share."
            )
        value, basis, tolerance = viable[0]
        if len(viable) > 1 and abs(value - viable[1][0]) > min(tolerance, viable[1][2]):
            raise BacktestDataError(f"Ambiguous spinoff valuation units for {ticker} on {day}.")
        values[ticker] = value
        emit("actions", {"date": day, "ticker": ticker, "action": "spinoff_adjustment_validated", "cash": 0,
             "basis": f"{basis}_source_valuation",
             "reason": f"Source noncash value {source_value:.9g} converts to {value:.9g} USD per raw parent share. "
                       f"Implied total distribution {expected:.9g}, rounding range [{lower:.9g}, {upper:.9g}]."})
    return dict(values)


def credit_dividends(portfolio, entitlements, previous_bars, current_bars, config, day, emit, *, noncash_distributions=None, source_basis=None):
    for ticker, (quantity, value) in entitlements.items():
        current, previous = current_bars.get(ticker), previous_bars.get(ticker)
        if config.dividend_basis == "raw":
            raw, basis = value, "raw_configured"
        else:
            if current is None:
                raise BacktestDataError(f"Missing ex-date price to validate dividend units for {ticker}.")
            split_adjusted = value * current.factor
            if config.dividend_basis == "split_adjusted":
                raw, basis = split_adjusted, "split_adjusted_configured"
            else:
                expected = distribution_per_raw_share(previous, current)
                lower, upper = distribution_bounds_per_raw_share(previous, current, config.source_price_tick)
                noncash = (noncash_distributions or {}).get(ticker, 0)
                expected, lower, upper = expected - noncash, lower - noncash, upper - noncash
                tolerance = max(0.02, abs(expected) * 0.05)
                options = [(max(lower - amount, amount - upper, 0), abs(amount - expected), amount, label)
                    for amount, label in _dividend_amounts(value, current.factor, source_basis)]
                viable = [item for item in options if item[0] <= tolerance]
                if not viable:
                    raise BacktestDataError(f"Cash dividend units/adjustment mismatch for {ticker} on {day}; inspect the source action and prices.")
                if source_basis is None and len(viable) > 1 and abs(value - split_adjusted) > tolerance:
                    raise BacktestDataError(f"Ambiguous dividend units within source precision for {ticker} on {day}; review the source and configure dividend_basis explicitly.")
                _, _, raw, basis = min(viable)
                if source_basis is not None:
                    basis = source_basis + "_source_validated"
        gross = quantity * money(raw)
        withholding = gross * money(config.dividend_withholding)
        portfolio.cash += gross - withholding
        emit("actions", {"date": day, "ticker": ticker, "action": "cash_dividend_ex_date_close",
                         "quantity": quantity, "gross_dividend": gross, "withholding": withholding,
                         "cash": gross - withholding, "basis": basis})

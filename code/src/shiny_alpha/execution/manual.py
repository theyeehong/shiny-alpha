"""Offline manual-order drafts and position reconciliation; no broker connection."""

import csv
from datetime import date
from decimal import Decimal, ROUND_FLOOR
import hashlib
import json
from pathlib import Path

from shiny_alpha.core.locking import exclusive_lock
from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.execution.fees.moomoo_malaysia import MoomooMalaysiaFees
from shiny_alpha.execution.orders import affordable_shares
from shiny_alpha.research.accounting import number


DRAFT_COLUMNS = ("asof", "ticker", "side", "quantity", "reference_price", "estimated_price",
                 "estimated_fees", "status", "reason", "fractional_sale_review")


def snapshot_rows(file, asof, value_field):
    """A normalized manual input CSV: date,ticker,<value_field>; exact as-of."""
    result = {}
    with Path(file).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"date", "ticker", value_field} <= set(reader.fieldnames or []):
            raise ValueError(f"Input requires date,ticker,{value_field} columns: {file}")
        for row in reader:
            if date.fromisoformat(row["date"]) != asof:
                raise ValueError(f"Stale/future input date in {file}; every row must match {asof}.")
            ticker = row["ticker"].strip()
            value = number(row, value_field)
            if not ticker or ticker in result or value < 0:
                raise ValueError("Manual snapshot tickers must be unique/nonempty and values nonnegative.")
            if value_field == "price" and value <= 0:
                raise ValueError("Manual quote prices must be positive.")
            result[ticker] = value
    return result


def draft_orders(held, desired, quotes, cash, asof, nav, reserve, fees, slippage_bps, *, priority=None):
    """Estimate trades, optionally sizing ranked buys to the remaining budget."""
    orders = []
    deltas = {ticker: desired[ticker] - held.get(ticker, Decimal(0)) for ticker in desired}
    sells = sorted(ticker for ticker, delta in deltas.items() if delta < 0)
    buys = [ticker for ticker in (sorted(deltas) if priority is None else priority) if deltas[ticker] > 0]
    for side, tickers in (("sell", sells), ("buy", buys)):
        direction = Decimal(1) if side == "buy" else Decimal(-1)
        for ticker in tickers:
            delta = deltas[ticker]
            quantity = -delta if side == "sell" else delta.to_integral_value(rounding=ROUND_FLOOR)
            if quantity == 0:
                continue
            price = quotes[ticker] * (1 + direction * Decimal(str(slippage_bps)) / 10000)
            requested = quantity
            if side == "buy" and priority is not None:
                affordable = affordable_shares(max(Decimal(0), cash - nav * reserve), quotes[ticker], fees, slippage_bps)
                quantity = min(quantity, affordable)
            fee = fees.quote(side, quantity or requested, price).total
            projected = cash - direction * (quantity or requested) * price - fee
            reason = "insufficient_estimated_cash" if projected < 0 else (
                "cash_reserve_would_be_breached" if side == "buy" and (quantity == 0 or projected < nav * reserve) else "")
            orders.append({"asof": asof, "ticker": ticker, "side": side, "quantity": quantity or requested,
                "reference_price": quotes[ticker], "estimated_price": price, "estimated_fees": fee,
                "status": "blocked" if reason else "draft_not_submitted",
                "reason": reason or ("buy_resized_to_cash" if quantity < requested else ""),
                "fractional_sale_review": side == "sell" and quantity != quantity.to_integral_value()})
            if not reason:
                cash = projected
    return orders, cash


def prepare_orders(paths, *, holdings_file, targets_file, quotes_file, cash, asof, config):
    """Draft fixed target deltas using same-date user-supplied quotes and account data.

    No current signals are calculated, no yfinance fetch is implied and no
    order is submitted. Repeated identical inputs reuse the same proposal ID.
    """
    files = {name: Path(file).expanduser().resolve() for name, file in
             (("holdings", holdings_file), ("targets", targets_file), ("quotes", quotes_file))}
    hashes = {name: checksum(file) for name, file in files.items()}
    cash = number({"cash": cash}, "cash")
    if cash < 0:
        raise ValueError("Account cash cannot be negative.")
    held = snapshot_rows(files["holdings"], asof, "quantity")
    targets = snapshot_rows(files["targets"], asof, "target_quantity")
    quotes = snapshot_rows(files["quotes"], asof, "price")
    missing = (set(held) | set(targets)) - set(quotes)
    if missing:
        raise ValueError(f"Missing same-date quotes: {', '.join(sorted(missing))}")
    if not targets:
        raise ValueError("Provide explicit targets; an empty file cannot authorize liquidation. Use explicit zero targets to exit.")
    # Untargeted existing positions stay unchanged. Exits must be explicit.
    desired = {**held, **targets}
    nav = cash + sum((quantity * quotes[ticker] for ticker, quantity in held.items()), Decimal(0))
    if nav <= 0:
        raise ValueError("Account equity must be positive.")
    for ticker, quantity in desired.items():
        if quantity > held.get(ticker, 0) and quantity * quotes[ticker] / nav > Decimal(str(config.max_weight)) + Decimal("1e-9"):
            raise ValueError(f"Proposed increase in {ticker} exceeds configured max_weight.")
    fee_path = (paths.code / config.fee_config).resolve()
    fees, _ = MoomooMalaysiaFees.load(fee_path)
    fingerprint = hashlib.sha256(json.dumps({"inputs": hashes, "cash": str(cash), "date": asof.isoformat(),
        "fee_sha256": checksum(fee_path), "slippage_bps": config.slippage_bps, "max_weight": config.max_weight,
        "cash_reserve": config.cash_reserve}, sort_keys=True).encode()).hexdigest()
    output = paths.data / "deployment/proposals" / fingerprint[:24]
    with exclusive_lock(paths.data / "cache/locks/manual-proposals.lock"):
        if (output / "proposal.json").is_file():
            return output / "proposal.json"
        output.mkdir(parents=True, exist_ok=True)
        orders, available_cash = draft_orders(held, desired, quotes, cash, asof, nav,
                                              Decimal(str(config.cash_reserve)), fees, config.slippage_bps)
        if hashes != {name: checksum(file) for name, file in files.items()}:
            raise ValueError("Manual input files changed while drafting orders.")
        with (output / "orders.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=DRAFT_COLUMNS)
            writer.writeheader()
            writer.writerows(orders)
        report = {"status": "draft_not_submitted", "created_at": utc_now(), "asof": asof.isoformat(),
            "proposal_id": fingerprint[:24], "input_fingerprint": fingerprint, "input_sha256": hashes,
            "fee_profile_sha256": checksum(fee_path), "estimated_starting_equity": str(nav),
            "starting_cash": str(cash), "estimated_cash_after_accepted_drafts": str(available_cash),
            "orders": len(orders), "blocked_orders": sum(row["status"] == "blocked" for row in orders),
            "limits": ["Offline draft only; no broker submission or actual fill is recorded.",
                "Same-date quotes are user-supplied and not independently verified. Actual fills, fees and settlement may differ.",
                "Untargeted holdings remain unchanged. Explicit zero targets are required for exits.",
                "Fractional sales need broker eligibility review. Whole-share buy rounding can leave a target unmet.",
                "Estimated sells fund estimated buys; settlement restrictions are not modelled. Review the draft before manual submission."]}
        write_json(output / "proposal.json", report)
    return output / "proposal.json"


def reconcile_positions(paths, *, expected_file, actual_file, expected_cash, actual_cash, asof):
    expected = snapshot_rows(expected_file, asof, "quantity")
    actual = snapshot_rows(actual_file, asof, "quantity")
    differences = [{"ticker": ticker, "expected": str(expected.get(ticker, 0)), "actual": str(actual.get(ticker, 0)),
                    "difference": str(actual.get(ticker, Decimal(0)) - expected.get(ticker, Decimal(0)))}
                   for ticker in sorted(set(expected) | set(actual))
                   if abs(actual.get(ticker, Decimal(0)) - expected.get(ticker, Decimal(0))) > Decimal("1e-9")]
    cash_delta = number({"cash": actual_cash}, "cash") - number({"cash": expected_cash}, "cash")
    report = {"created_at": utc_now(), "asof": asof.isoformat(), "position_differences": differences,
              "cash_difference": str(cash_delta), "status": "matched" if not differences and abs(cash_delta) <= Decimal("0.01") else "mismatched",
              "input_sha256": {"expected": checksum(Path(expected_file)), "actual": checksum(Path(actual_file))},
              "scope": "User-supplied position and cash snapshots; no broker data is fetched and no account is altered."}
    output = paths.data / "deployment/reconciliations" / new_run_id()
    output.mkdir(parents=True)
    write_json(output / "reconciliation.json", report)
    return output / "reconciliation.json"

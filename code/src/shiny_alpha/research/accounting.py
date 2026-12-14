"""Independent replay of saved cash and share ledgers; no simulator imports."""

from contextlib import ExitStack
import csv
from datetime import date, datetime
from decimal import Decimal
from itertools import groupby
import json
from pathlib import Path

from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.execution.otc_notices import published_before_open


class AccountingError(ValueError):
    pass


def number(row, key, default=None):
    value = row.get(key)
    if value is None or value == "":
        if default is None:
            raise AccountingError(f"Missing numeric field {key}.")
        value = default
    result = Decimal(str(value))
    if not result.is_finite():
        raise AccountingError(f"Nonfinite {key}.")
    return result


def equal(actual, expected, label, tolerance=Decimal("0.000001")):
    if abs(actual - expected) > tolerance + abs(expected) * Decimal("1e-12"):
        raise AccountingError(f"{label}: recorded {actual}, independently calculated {expected}.")


class DailyRows:
    def __init__(self, stream, fields):
        reader = csv.DictReader(stream)
        if not set(fields) <= set(reader.fieldnames or []):
            raise AccountingError(f"CSV is missing fields: {', '.join(fields)}.")
        self.groups = iter(groupby(reader, key=lambda row: row["date"]))
        self.previous = ""
        self.current = None
        self.advance()

    def advance(self):
        group = next(self.groups, None)
        if group is None:
            self.current = None
            return
        day, rows = group
        date.fromisoformat(day)
        if day <= self.previous:
            raise AccountingError("Ledger dates must be sorted and non-repeated across groups.")
        self.previous = day
        self.current = (day, list(rows))

    def take(self, day):
        if self.current and self.current[0] < day:
            raise AccountingError(f"Ledger rows on {self.current[0]} have no equity session.")
        if self.current and self.current[0] == day:
            rows = self.current[1]
            self.advance()
            return rows
        return []


def reconcile_ledgers(folder, initial_capital, *, output=None):
    """Replay all sessions, retaining only current positions and daily P&L.

    Uses the engine's documented opening-actions -> trades -> closing-dividends
    timing, but implements arithmetic independently. It verifies ledger
    consistency, not correctness/completeness of vendor action consideration.
    Each audit gets a new directory; primary experiment files are untouched.
    """
    folder = Path(folder)
    output = Path(output) if output else folder / "accounting" / new_run_id()
    output.mkdir(parents=True, exist_ok=False)
    report = {"schema_version": 1, "created_at": utc_now(), "status": "running",
              "sessions_checked": 0, "errors": [], "initial_capital": str(initial_capital),
              "scope": "Independent daily cash/share replay and marks; source-event truth is not certified.",
              "tolerances": {"cash_usd": "0.000001 + 1e-12 relative", "shares": "1e-9 + 1e-12 relative"}}
    current_day = None
    names = ("equity.csv", "orders.csv", "actions.csv", "holdings.csv")
    try:
        manifest_file = folder / 'manifest.json'
        manifest = json.loads(manifest_file.read_text(encoding='utf-8')) if manifest_file.is_file() else {}
        preopen_exits = {}
        for notice in manifest.get('otc_notices', {}).get('records', []):
            if notice.get('allow_same_day_open') is True and notice.get('kind') == 'otc_move':
                published = datetime.fromisoformat(notice['published_at'])
                if published_before_open(published) and published.date() <= date.fromisoformat(notice['last_exchange_session']):
                    preopen_exits[notice['security_id']] = published.date().isoformat()
        execution_model=manifest.get('execution_model','next_open')
        fixed=manifest.get('configuration',{}).get('sizing_mode')=='fixed_notional'
        position_budget = number(manifest["configuration"], "entry_budget") if fixed and execution_model == "next_open" else None
        if fixed:
            names=(*names,'funding.csv')
        if execution_model not in {'next_open','close_to_open'}:
            raise AccountingError('Unknown execution model in saved manifest.')
        report['execution_model']=execution_model
        report["input_sha256"] = {name: checksum(folder / name) for name in names}
        cash = number({"initial": initial_capital}, "initial")
        if cash <= 0:
            raise AccountingError("Initial capital must be positive.")
        positions, previous_equity, previous_date = {}, cash, ""
        totals = {name: Decimal(0) for name in ("fees", "slippage", "gross_dividends", "withholding", "corporate_cash")}
        with ExitStack() as stack:
            ledgers = {name: DailyRows(stack.enter_context((folder / f"{name}.csv").open(encoding="utf-8-sig", newline="")), fields)
                       for name, fields in {"orders": ("date", "ticker", "status", "side", "quantity"),
                           "actions": ("date", "ticker", "action", "cash"),
                           "holdings": ("date", "ticker", "quantity", "raw_close", "market_value")}.items()}
            if fixed:
                ledgers['funding']=DailyRows(stack.enter_context((folder/'funding.csv').open(encoding='utf-8-sig',newline='')),('date','session','amount','cash_after','reason'))
            equity = csv.DictReader(stack.enter_context((folder / "equity.csv").open(encoding="utf-8-sig", newline="")))
            pnl_stream = stack.enter_context((output / "daily_pnl.csv").open("w", encoding="utf-8", newline=""))
            fields = ["date", "equity_change", "market_and_corporate_pnl", "fees", "slippage",
                      "gross_dividends", "withholding", "corporate_cash", "traded_notional", "turnover", "external_flow", "net_trading_pnl"]
            pnl = csv.DictWriter(pnl_stream, fieldnames=fields)
            pnl.writeheader()
            for row in equity:
                current_day = row["date"]
                date.fromisoformat(current_day)
                if current_day <= previous_date:
                    raise AccountingError("Equity dates must be strictly increasing.")
                previous_date = current_day
                day_totals = dict.fromkeys(totals, Decimal(0))
                terminal, entitled = {}, dict(positions)
                actions = ledgers["actions"].take(current_day)
                for action in actions:
                    kind, ticker = action["action"], action["ticker"]
                    amount = number(action, "cash", 0)
                    held = positions.get(ticker, Decimal(0))
                    if kind == "cash_dividend_ex_date_close":
                        continue
                    if kind == "split":
                        equal(number(action, "quantity"), held, f"{ticker} split entering shares", Decimal("1e-9"))
                        ratio = number(action, "ratio")
                        if ratio <= 0:
                            raise AccountingError("Nonpositive split ratio.")
                        new = held * ratio
                        equal(number(action, "new_quantity"), new, f"{ticker} split shares", Decimal("1e-9"))
                        positions[ticker] = new
                        entitled[ticker] = new
                        equal(amount, Decimal(0), "Split cash")
                    elif kind in {"acquisitioncash", "acquisitionstock", "manual_cash_exit", "equitycancellation"}:
                        if ticker not in terminal:
                            terminal[ticker] = held
                        equal(number(action, "quantity"), terminal[ticker], f"{ticker} terminal shares", Decimal("1e-9"))
                        positions[ticker] = Decimal(0)
                        if kind == "equitycancellation":
                            equal(amount,Decimal(0),"Cancelled equity cash")
                            equal(number(action,"new_quantity"),Decimal(0),"Cancelled ending shares")
                        if kind == "acquisitionstock":
                            child, quantity = action.get("new_ticker"), number(action, "new_quantity")
                            if not child or quantity <= 0:
                                raise AccountingError("Invalid acquisition receiving shares.")
                            positions[child] = positions.get(child, Decimal(0)) + quantity
                            equal(amount, Decimal(0), "Stock acquisition cash")
                        elif amount < 0:
                            raise AccountingError("Negative terminal cash.")
                        cash += amount
                        day_totals["corporate_cash"] += amount
                    elif kind == "spinoff":
                        equal(number(action, "quantity"), held, f"{ticker} spinoff entitlement", Decimal("1e-9"))
                        new = number(action, "quantity") * number(action, "ratio")
                        equal(number(action, "new_quantity"), new, "Spinoff receipt", Decimal("1e-9"))
                        child = action.get("new_ticker")
                        if not child or new <= 0:
                            raise AccountingError("Invalid spinoff receiving shares.")
                        positions[child] = positions.get(child, Decimal(0)) + new
                        equal(amount, Decimal(0), "Spinoff cash")
                    elif kind in {"acquisitionby", "acquisitionof", "spinoffdividend", "spinoff_adjustment_validated",
                                  "split_factor_rounding", "adjusted_price_rounding", "adrratiosplit", "spacmerger", "spacunitseparation"}:
                        equal(amount, Decimal(0), f"Informational action {kind} cash")
                    else:
                        raise AccountingError(f"Unsupported ledger action {kind!r} for {ticker}.")
                notional_total = Decimal(0)
                flows=ledgers['funding'].take(current_day) if fixed else []
                if any(item['session'] not in {'open','close'} for item in flows):
                    raise AccountingError('Unknown funding session.')
                if [item['session'] for item in flows]!=sorted([item['session'] for item in flows],key=lambda x:0 if x=='open' else 1):
                    raise AccountingError('Opening funding must precede closing funding.')
                if len({item['session'] for item in flows})!=len(flows):
                    raise AccountingError('Multiple funding adjustments in one session phase.')
                external_flow=Decimal(0)
                def apply_funding(phase):
                    nonlocal cash,external_flow
                    for item in flows:
                        if item['session']!=phase:continue
                        amount=number(item,'amount')
                        if position_budget is not None:
                            if phase != "open" or amount == 0 or item["reason"] != "fixed_entry_budget_reset":
                                raise AccountingError("Invalid funding adjustment for fixed equity entries.")
                        elif phase=='open' and (amount<=0 or item['reason']!='mandatory_exit_fee_top_up'):
                            raise AccountingError('Opening funding must be an exit-fee top-up.')
                        if phase=='close' and item['reason']!='fixed_daily_budget_reset':
                            raise AccountingError('Unknown closing funding reason.')
                        cash+=amount
                        external_flow+=amount
                        if cash<0:raise AccountingError('Funding withdrawal exceeded available cash.')
                        equal(number(item,'cash_after'),cash,'Cash after external funding')
                        if position_budget is not None:
                            slots = cash / position_budget
                            if not 1 <= slots <= manifest["configuration"]["holdings"] or slots != slots.to_integral_value():
                                raise AccountingError("Fixed entry funding must cover a whole number of positions within the holdings limit.")
                        elif phase=='close':equal(cash,number(manifest['configuration'],'daily_budget'),'Fixed closing budget')
                apply_funding('open')
                closing_funded=False
                previous_phase=-1
                for order in ledgers["orders"].take(current_day):
                    if fixed and order.get('execution_session')=='close' and not closing_funded:
                        apply_funding('close')
                        closing_funded=True
                    if order["status"] == "rejected":
                        continue
                    if order["status"] != "filled" or order["side"] not in {"buy", "sell"}:
                        raise AccountingError("Unknown order status or side.")
                    phase=order.get('execution_session') or 'open'
                    if execution_model=='close_to_open':
                        expected_phase='close' if order['side']=='buy' else 'open'
                        if phase!=expected_phase or (phase=='close' and order.get('sizing_assumption')!='idealized_close_sizing'):
                            raise AccountingError('Overnight fill has an invalid session or undeclared closing-price sizing.')
                    elif phase!='open':
                        raise AccountingError('Next-open strategy contains a closing fill.')
                    phase_rank=0 if phase=='open' else 1
                    if phase_rank<previous_phase:
                        raise AccountingError('Opening fills must precede closing fills within each session.')
                    previous_phase=phase_rank
                    same_close=(execution_model=='close_to_open' and phase=='close' and order.get('decision_session')=='close' and order.get('decision_date')==current_day)
                    same_open_exit = (execution_model == 'next_open' and phase == 'open'
                                      and order['side'] == 'sell' and order.get('reason') == 'announced_otc_move'
                                      and order.get('decision_session') == 'announcement'
                                      and order.get('decision_date') == current_day
                                      and preopen_exits.get(order.get('security_id')) == current_day)
                    if not order.get('decision_date') or (not (same_close or same_open_exit)
                                                          and order['decision_date'] >= current_day):
                        raise AccountingError('An executed order lacks a valid earlier decision, verified pre-open exit notice or explicitly idealized same-close sizing.')
                    quantity, price, fee = (number(order, field) for field in ("quantity", "fill_price", "fees"))
                    if quantity <= 0 or price <= 0 or fee < 0:
                        raise AccountingError("Invalid fill quantity/price/fee.")
                    buy = order["side"] == "buy"
                    if buy and quantity != quantity.to_integral_value():
                        raise AccountingError("A buy is not whole-share.")
                    notional = quantity * price
                    if buy and position_budget is not None:
                        if order.get("sizing_assumption") != "fixed_prior_close_budget" or notional + fee > position_budget:
                            raise AccountingError("Fixed equity entry violates its declared prior-close budget.")
                    equal(number(order, "notional"), notional, "Fill notional")
                    reference = number(order,'reference_price') if order.get('reference_price') else number(order, "reference_open")
                    if phase=='open' and order.get('reference_open'):
                        equal(number(order,'reference_open'),reference,'Opening price reference')
                    slip = quantity * abs(price - reference)
                    if reference <= 0 or (price < reference if buy else price > reference):
                        raise AccountingError("Fill slippage has an invalid direction/reference.")
                    equal(number(order, "slippage_cost"), slip, "Fill slippage")
                    components = [number(order, key, 0) for key in order if key.startswith("fee_")]
                    if any(value < 0 for value in components):
                        raise AccountingError("Negative fee component.")
                    if components:
                        equal(sum(components, Decimal(0)), fee, "Fee component total")
                    ticker = order["ticker"]
                    positions[ticker] = positions.get(ticker, Decimal(0)) + (quantity if buy else -quantity)
                    cash += (-notional if buy else notional) - fee
                    if positions[ticker] < 0 or cash < 0:
                        raise AccountingError("Replayed fill violates long-only/cash-funded constraints.")
                    equal(number(order, "cash_after"), cash, "Cash immediately after fill")
                    day_totals["fees"] += fee
                    day_totals["slippage"] += slip
                    notional_total += notional
                if not closing_funded:apply_funding('close')
                for action in actions:
                    if action["action"] != "cash_dividend_ex_date_close":
                        continue
                    equal(number(action, "quantity"), entitled.get(action["ticker"], Decimal(0)), "Dividend entitled shares", Decimal("1e-9"))
                    gross, tax, net = (number(action, key) for key in ("gross_dividend", "withholding", "cash"))
                    if not 0 <= tax <= gross:
                        raise AccountingError("Invalid gross dividend/withholding.")
                    equal(net, gross - tax, "Net dividend")
                    cash += net
                    day_totals["gross_dividends"] += gross
                    day_totals["withholding"] += tax
                positions = {ticker: value for ticker, value in positions.items() if value != 0}
                seen, marked = set(), Decimal(0)
                for holding in ledgers["holdings"].take(current_day):
                    ticker = holding["ticker"]
                    if ticker in seen:
                        raise AccountingError(f"Duplicate held ticker {ticker}.")
                    seen.add(ticker)
                    quantity, close = number(holding, "quantity"), number(holding, "raw_close")
                    if quantity <= 0 or close <= 0:
                        raise AccountingError("Nonpositive held shares or mark.")
                    equal(quantity, positions.get(ticker, Decimal(0)), f"{ticker} closing shares", Decimal("1e-9"))
                    value = quantity * close
                    equal(number(holding, "market_value"), value, f"{ticker} marked value")
                    marked += value
                if seen != set(positions):
                    raise AccountingError(f"Held ticker set differs from replay: {sorted(seen ^ set(positions))}.")
                equal(number(row, "positions"), Decimal(len(positions)), "Held security count")
                equal(number(row, "cash"), cash, "Closing cash")
                equal(number(row, "positions_value"), marked, "Closing positions value")
                nav = cash + marked
                equal(number(row, "equity"), nav, "Closing equity")
                change = nav - previous_equity
                market_pnl = change-external_flow + day_totals["fees"] + day_totals["slippage"] - day_totals["gross_dividends"] + day_totals["withholding"]
                pnl.writerow({"date": current_day, "equity_change": change,
                              "market_and_corporate_pnl": market_pnl, **day_totals,
                              "traded_notional": notional_total,
                              "turnover": notional_total / previous_equity if previous_equity > 0 else "",
                              'external_flow':external_flow,'net_trading_pnl':change-external_flow})
                for name in totals:
                    totals[name] += day_totals[name]
                previous_equity = nav
                report["sessions_checked"] += 1
            if not report["sessions_checked"]:
                raise AccountingError("No complete equity sessions.")
            if any(ledger.current is not None for ledger in ledgers.values()):
                raise AccountingError("Ledger rows exist after the last equity session.")
        if {name: checksum(folder / name) for name in names} != report["input_sha256"]:
            raise AccountingError("Ledger inputs changed during reconciliation.")
        report.update(status="passed", final_cash=str(cash), final_equity=str(previous_equity),
                      final_positions={key: str(value) for key, value in positions.items()},
                      totals={key: str(value) for key, value in totals.items()})
    except Exception as error:
        report.update(status="failed", failed_date=current_day)
        report["errors"].append(f"{type(error).__name__}: {error}")
    report["completed_at"] = utc_now()
    write_json(output / "accounting.json", report)
    (output / "accounting.md").write_text(
        "# Daily accounting replay\n\n" + f"Status: **{report['status']}**\n\nSessions checked: {report['sessions_checked']}\n\n"
        + report["scope"] + "\n\n" + "\n".join("- " + error for error in report["errors"])
        + "\n\n`daily_pnl.csv` separates fees, slippage and dividends from a residual market-and-corporate P&L. "
          "That residual includes corporate stock distributions and price changes; it is not independently sourced return attribution. "
          "Turnover is gross traded notional / previous equity (not half-turnover). Failed reports contain partial diagnostics only.\n",
        encoding="utf-8")
    return output / "accounting.json"

"""Hand-calculated simulator controls, runnable offline without market data."""

from datetime import date
from decimal import Decimal
import json

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.backtest.models import Action, Bar
from shiny_alpha.data.ingestion import new_run_id, utc_now, write_json
from shiny_alpha.execution.fees.base import FeeQuote
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.reporting.backtest import ResultWriter
from shiny_alpha.research.accounting import reconcile_ledgers, equal
from shiny_alpha.signals.base import Candidate


class ControlMarket:
    def __init__(self):
        self.sessions = [date(2020, 1, day) for day in (1, 2, 3, 6, 7)]
        self.dates = self.sessions[1:]
        self.benchmark = {day: Bar("SPY", day, 100, 100, 100, 100, 1000000) for day in self.sessions}
        self.prices = {(day, "AAA"): Bar("AAA", day, 100, 100, 100, 100, 1000000) for day in self.sessions}
        self.events = []

    def security_id(self, ticker):
        return {"AAA": "001", "ACQ": "002", "CHD": "003"}[ticker]

    def bars(self, day, tickers):
        return {ticker: self.prices[(day, ticker)] for ticker in tickers if (day, ticker) in self.prices}

    def actions(self, after, through, tickers):
        return [item for item in self.events if after < item.date <= through and item.ticker in tickers]

    def previous_session(self, day):
        return self.sessions[self.sessions.index(day) - 1]

    def next_session(self, day):
        index = self.sessions.index(day) + 1
        return self.sessions[index] if index < len(self.sessions) else None


class ControlSignal:
    def candidates(self, market, asof):
        return [Candidate("AAA", "001", 1, float(market.bars(asof, {"AAA"})["AAA"].raw_close), .2, 1e7)]


class ControlFees:
    def __init__(self, amount=0):
        self.amount = Decimal(str(amount))

    def quote(self, side, quantity, price):
        return FeeQuote({"commission": self.amount})


def control_case(name):
    market = ControlMarket()
    event_day = market.dates[2]
    options, fees = {}, ControlFees()
    curve, cash, holdings = [1000] * 4, 0, {"AAA": 10}
    if name == "appreciating_buy_and_hold":
        for day, price in zip(market.sessions, (100, 100, 105, 110, 120)):
            market.prices[(day, "AAA")] = Bar("AAA", day, price, price, price, price, 1000000)
        curve = [1000, 1050, 1100, 1200]
    elif name in {"split", "reverse_split"}:
        ratio = 2 if name == "split" else .5
        adjusted = 100 / ratio
        for day in market.sessions:
            market.prices[(day, "AAA")] = Bar("AAA", day, adjusted, adjusted, adjusted,
                                               100 if day < event_day else adjusted, 1000000)
        market.events = [Action("AAA", event_day, "split", ratio)]
        holdings = {"AAA": 20 if ratio == 2 else 5}
    elif name == "cash_dividend":
        for day in market.sessions:
            price = 100 if day < event_day else 99
            market.prices[(day, "AAA")] = Bar("AAA", day, price, price, 99, price, 1000000)
        market.events = [Action("AAA", event_day, "dividend", 1)]
        options["dividend_basis"] = "raw"
        curve, cash = [1000, 1000, 997, 997], 7  # 10 shares * $1 * (1 - .30).
    elif name in {"cash_acquisition", "mixed_acquisition"}:
        source_date = market.dates[1]  # Last-trade date; settle next session.
        if name == "cash_acquisition":
            market.events = [Action("AAA", source_date, "acquisitioncash", 110)]
            curve, cash, holdings = [1000, 1000, 1100, 1100], 1100, {}
        else:
            market.events = [Action("AAA", source_date, "acquisitioncash", 5),
                             Action("AAA", source_date, "acquisitionstock", 2, "ACQ")]
            for day in market.sessions:
                market.prices[(day, "ACQ")] = Bar("ACQ", day, 50, 50, 50, 50, 1000000)
            curve, cash, holdings = [1000, 1000, 1050, 1050], 50, {"ACQ": 20}
    elif name == "stock_spinoff":
        for day in market.sessions:
            price = 100 if day < event_day else 90
            market.prices[(day, "AAA")] = Bar("AAA", day, price, price, 100, price, 1000000)
            market.prices[(day, "CHD")] = Bar("CHD", day, 20, 20, 20, 20, 1000000)
        market.events = [Action("AAA", event_day, "spinoff", .5, "CHD"),
                         Action("AAA", event_day, "spinoffdividend", 10, "CHD")]
        holdings = {"AAA": 10, "CHD": 5}
    elif name == "fees_and_slippage":
        options.update(cash_reserve=.1, slippage_bps=100)
        fees = ControlFees(2)
        curve, cash, holdings = [989] * 4, 89, {"AAA": 9}  # $1000 - 9*$101 - $2.
    elif name != "flat_buy_and_hold":
        raise ValueError(name)
    config = BacktestConfig(start=market.dates[0], end=market.dates[-1], initial_capital=1000,
        holdings=1, max_weight=1, **{"cash_reserve": 0, "slippage_bps": 0, **options})
    return market, config, fees, curve, cash, holdings


CASES = ("flat_buy_and_hold", "appreciating_buy_and_hold", "split", "reverse_split",
         "cash_dividend", "cash_acquisition", "mixed_acquisition", "stock_spinoff", "fees_and_slippage")


def run_controls(paths, emit=print):
    output = paths.data / "experiments/engine_checks" / new_run_id()
    output.mkdir(parents=True)
    report = {"created_at": utc_now(), "cases": [], "scope": "Synthetic controls with hand-calculated daily equity, final cash and shares; no vendor data or profitability claim."}
    for name in CASES:
        folder = output / name
        folder.mkdir()
        writer = ResultWriter(folder)
        result = {"name": name, "status": "failed"}
        try:
            market, config, fees, curve, cash, shares = control_case(name)
            portfolio = simulate(market, config, ControlSignal(), EqualWeight(1), fees, [], writer.emit)
            writer.close()
            equal(portfolio.cash, Decimal(cash), "Control final cash")
            if portfolio.positions != {key: Decimal(value) for key, value in shares.items()}:
                raise ValueError("Control final share quantities differ from the hand-calculated result.")
            if len(writer.equity) != len(curve):
                raise ValueError("Control session count differs.")
            for row, expected in zip(writer.equity, curve):
                equal(row["equity"], Decimal(expected), f"Control equity on {row['date']}")
            audit = reconcile_ledgers(folder, config.initial_capital)
            if json.loads(audit.read_text())["status"] != "passed":
                raise ValueError(f"Control accounting replay failed: {audit}")
            result.update(status="passed", expected_equity=curve, expected_cash=cash, expected_positions=shares)
        except Exception as error:
            result["error"] = f"{type(error).__name__}: {error}"
        finally:
            writer.close()
        report["cases"].append(result)
        emit(f"Engine control {name}: {result['status']}")
    report.update(status="passed" if all(row["status"] == "passed" for row in report["cases"]) else "failed", completed_at=utc_now())
    write_json(output / "engine_checks.json", report)
    emit(f"Engine checks: {paths.get_display_uri(output / 'engine_checks.json')}")
    return output / "engine_checks.json"

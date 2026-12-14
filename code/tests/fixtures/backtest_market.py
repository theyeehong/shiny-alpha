"""In-memory fixtures for cash and event accounting, never real market data."""

from collections import defaultdict
from datetime import date

from shiny_alpha.backtest.models import Bar
from shiny_alpha.execution.fees.base import FeeQuote
from shiny_alpha.signals.base import Candidate


class ZeroFees:
    def quote(self, side, quantity, price):
        return FeeQuote({})


class MemoryMarket:
    def __init__(self):
        self.sessions = [date(2020, 1, day) for day in (1, 2, 3, 6, 7)]
        self.dates = self.sessions[1:]
        self.benchmark = {day: Bar("SPY", day, 100, 100, 100, 100, 1000000) for day in self.sessions}
        self.prices = {(day, "AAA"): Bar("AAA", day, 100, 100, 100, 100, 1000000) for day in self.sessions}
        self.events = []

    def security_id(self, ticker):
        return {"AAA": "001", "ACQ": "002"}[ticker]

    def bars(self, day, tickers):
        return {ticker: self.prices[(day, ticker)] for ticker in tickers if (day, ticker) in self.prices}

    def actions(self, after, through, tickers):
        return [item for item in self.events if after < item.date <= through and item.ticker in tickers]

    def previous_session(self, day):
        return self.sessions[self.sessions.index(day) - 1]

    def next_session(self, day):
        index = self.sessions.index(day) + 1
        return self.sessions[index] if index < len(self.sessions) else None


class FixedSignal:
    def candidates(self, market, asof):
        raw = float(market.bars(asof, {"AAA"})["AAA"].raw_close)
        return [Candidate("AAA", "001", 0.2, raw, 0.2, 10000000)]


class MemoryRecorder:
    def __init__(self):
        self.rows = defaultdict(list)

    def emit(self, channel, record):
        self.rows[channel].append(dict(record))

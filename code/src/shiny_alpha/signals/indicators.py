"""Daily RSI and Bollinger rules evaluated only through the signal close."""

from bisect import bisect_left
from calendar import monthrange
from collections import deque
import math
from statistics import pstdev, stdev

from shiny_alpha.backtest.models import BacktestDataError
from shiny_alpha.signals.base import Candidate


def indicator_warmup(config, mean_period, rsi_period):
    return max(mean_period, config.volatility_sessions, config.liquidity_sessions, 10 * (rsi_period or 0))


def rsi_entry(close, mean, rsi, threshold):
    return (close > mean) & (rsi < threshold)


def bollinger_entry(close, mean, spread, width):
    return (close < mean) & (spread > 0) & (close <= mean - width * spread)


def bollinger_exit(close, mean, spread, width):
    return (close > mean) & (spread > 0) & (close >= mean + width * spread)


class RollingMean:
    def __init__(self, period, *, track_spread=False):
        self.period = period
        self.values = deque()
        self.total = 0.0
        self.sum_squares = 0.0 if track_spread else None

    def add(self, value):
        if len(self.values) == self.period:
            outgoing = self.values.popleft()
            self.total -= outgoing
            if self.sum_squares is not None:
                self.sum_squares -= outgoing * outgoing
        self.values.append(value)
        self.total += value
        if self.sum_squares is not None:
            self.sum_squares += value * value

    @property
    def mean(self):
        if len(self.values) == self.period:
            return self.total / self.period
        return None

    def spread(self, mean):
        variance = self.sum_squares / self.period - mean * mean
        if variance <= mean * mean * 1e-10:
            # Avoid cancellation in nearly flat windows.
            return pstdev(self.values)
        return math.sqrt(variance)


class WilderRsi:
    def __init__(self, period):
        self.period = period
        self.gain = self.loss = 0.0
        self.count = 0

    def add(self, change):
        gain, loss = max(change, 0), max(-change, 0)
        if self.count < self.period:
            self.gain += gain / self.period
            self.loss += loss / self.period
            self.count += 1
        else:
            self.gain += (gain - self.gain) / self.period
            self.loss += (loss - self.loss) / self.period

    @property
    def value(self):
        if self.count < self.period:
            return None
        if self.gain == self.loss == 0:
            return 50.0
        return 100 * self.gain / (self.gain + self.loss)


class PriceHistory:
    def __init__(self, config, mean_period, *, rsi_period=None):
        self.previous = None
        self.last_session = None
        self.prices = RollingMean(mean_period, track_spread=rsi_period is None)
        self.liquidity = RollingMean(config.liquidity_sessions)
        self.rsi = WilderRsi(rsi_period) if rsi_period is not None else None
        self.risk = (deque(maxlen=config.volatility_sessions)
                     if config.allocation == "inverse_volatility" else None)

    def add(self, session, close, volume):
        if self.previous is not None:
            if self.rsi is not None:
                self.rsi.add(close - self.previous)
            if self.risk is not None:
                self.risk.append(math.log(close / self.previous))
        self.last_session = session
        self.previous = close
        self.prices.add(close)
        if volume is None or not math.isfinite(volume) or volume < 0:
            self.liquidity = RollingMean(self.liquidity.period)
        else:
            self.liquidity.add(close * volume)

    def volatility(self):
        if self.risk is None:
            return None
        if len(self.risk) == self.risk.maxlen:
            return stdev(self.risk) * math.sqrt(252)
        return None


class IndicatorSignal:
    """Update rolling state once per ticker and session, with bounded SQL reads."""

    def __init__(self, config):
        self.config = config
        self.history = {}
        self.batch = {}
        self.batch_end = None
        self.processed = None
        self.observed = {}
        self.category_terms = tuple(term.lower() for term in config.category_terms)

    def _advance(self, market, index):
        day = market.sessions[index]
        if self.batch_end is None or day > self.batch_end:
            # Query one month at a time. The caller sees only the current day's
            # rows; later rows have no effect until their own decision close.
            self.batch_end = min(market.dates[-1], day.replace(day=monthrange(day.year, day.month)[1]))
            self.batch = {}
            for row in market.indicator_observations(day, self.batch_end):
                self.batch.setdefault(row[0], []).append(row)
        self.observed = {}
        seen = set()
        for _, ticker, close, raw, volume, security_id, category in self.batch.pop(day, []):
            if ticker in seen:
                raise BacktestDataError(f"Duplicate indicator input for {ticker} on {day}.")
            seen.add(ticker)
            if close is None or not math.isfinite(close) or close <= 0:
                continue
            history = self.history.get(ticker)
            if history is None or history.last_session != index - 1:
                history = self.history[ticker] = PriceHistory(
                    self.config, self.mean_period, rsi_period=self.rsi_period,
                )
            history.add(index, close, volume)
            self.observed[ticker] = raw, security_id, category, history

    def trade_intents(self, market, asof, held):
        index = bisect_left(market.sessions, asof)
        if index == len(market.sessions) or market.sessions[index] != asof:
            raise BacktestDataError("Indicator decisions require a benchmark session.")
        if self.processed is None:
            warmup = indicator_warmup(self.config, self.mean_period, self.rsi_period)
            self.processed = max(-1, index - warmup - 1)
        if index < self.processed:
            raise ValueError("Indicator decisions must be evaluated in chronological order.")
        for session in range(self.processed + 1, index + 1):
            self._advance(market, session)
        self.processed = index

        entries, exits = [], {}
        for ticker, (raw, security_id, category, history) in self.observed.items():
            close, mean = history.previous, history.prices.mean
            if mean is None:
                continue
            if ticker in held:
                reason = self.exit_reason(history, close, mean)
                if reason:
                    exits[ticker] = reason
                continue
            liquidity = history.liquidity.mean
            if (raw is None or not math.isfinite(raw) or raw < self.config.min_price
                    or liquidity is None or liquidity < self.config.min_average_dollar_volume
                    or (self.category_terms and not any(
                        term in (category or "").lower() for term in self.category_terms))):
                continue
            score = self.entry_score(history, close, mean)
            if score is None:
                continue
            volatility = history.volatility()
            if history.risk is not None and (volatility is None or volatility <= 0):
                continue
            entries.append(Candidate(ticker, security_id, score, raw, volatility, liquidity))
        entries.sort(key=lambda item: (-item.score, item.security_id, item.ticker))
        return entries, exits


class RsiSignal(IndicatorSignal):
    def __init__(self, config):
        super().__init__(config)
        self.mean_period = config.rsi_trend_sessions
        self.rsi_period = config.rsi_period

    def entry_score(self, history, close, mean):
        rsi = history.rsi.value
        if rsi is not None and rsi_entry(close, mean, rsi, self.config.rsi_entry):
            return 100 - rsi
        return None

    def exit_reason(self, history, close, mean):
        if close <= mean:
            return "rsi_trend_break"
        rsi = history.rsi.value
        if rsi is not None and rsi >= self.config.rsi_exit:
            return "rsi_recovery"
        return None


class BollingerSignal(IndicatorSignal):
    def __init__(self, config):
        super().__init__(config)
        self.mean_period = config.bollinger_period
        self.rsi_period = None

    def entry_score(self, history, close, mean):
        if close < mean:
            spread = history.prices.spread(mean)
            if bollinger_entry(close, mean, spread, self.config.bollinger_width):
                return (mean - close) / spread
        return None

    def exit_reason(self, history, close, mean):
        if close > mean:
            spread = history.prices.spread(mean)
            if bollinger_exit(close, mean, spread, self.config.bollinger_width):
                return "bollinger_upper_band"
        return None

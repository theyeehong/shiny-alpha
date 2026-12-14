"""Prepare equity indicator decisions in bounded, ticker-major batches."""

from bisect import bisect_left
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
import math

from shiny_alpha.backtest.models import BacktestDataError
from shiny_alpha.signals.base import Candidate
from shiny_alpha.signals.indicator_batch import IndicatorBatch, IndicatorPeriods
from shiny_alpha.signals.indicators import bollinger_entry, bollinger_exit, indicator_warmup, rsi_entry


@lru_cache(maxsize=1)
def _liquidity_kernel():
    from numba import njit, prange

    @njit(parallel=True)
    def calculate(close, volume, period, first, output):
        for column in prange(close.shape[1]):
            total, count = 0.0, 0
            for day in range(close.shape[0]):
                price, shares = close[day, column], volume[day, column]
                if not math.isfinite(price) or price <= 0 or not math.isfinite(shares) or shares < 0:
                    total, count = 0.0, 0
                else:
                    if count == period:
                        old = day - period
                        total -= close[old, column] * volume[old, column]
                    else:
                        count += 1
                    total += price * shares
                if day >= first and count == period:
                    output[day - first, column] = total / period

    return calculate


def _price_batches(market, sessions, batch_size, np, *, momentum=False):
    positions = {day: index for index, day in enumerate(sessions)}
    shape = (4 if momentum else 3, len(sessions), batch_size)
    prices = np.full(shape, np.nan)
    symbols = []
    rows = (market.indicator_history(sessions[0], sessions[-1], momentum=True) if momentum else
            market.indicator_history(sessions[0], sessions[-1]))
    for ticker, history in groupby(rows, key=lambda row: row[1]):
        dates, _, *fields, identities, categories = zip(*history)
        if len(dates) != len(set(dates)):
            raise BacktestDataError(f"Duplicate indicator input for {ticker} on its benchmark calendar.")
        positions_for_ticker = [positions[day] for day in dates]
        prices[:, positions_for_ticker, len(symbols)] = fields
        symbols.append((ticker, identities[0], categories[0]))
        if len(symbols) == batch_size:
            yield symbols, prices
            prices = np.full(shape, np.nan)
            symbols = []
    if symbols:
        yield symbols, prices[:, :, :len(symbols)]


@dataclass(frozen=True)
class EntryBatch:
    symbols: list
    offsets: object
    columns: object
    values: object


class BatchedIndicatorSignal:
    """Use precomputed features while making each decision on its own session."""

    def __init__(self, config, market):
        self.config = config
        self.rsi_period = config.rsi_period if config.strategy == "rsi" else None
        self.mean_period = config.rsi_trend_sessions if self.rsi_period is not None else config.bollinger_period
        self.risk_period = config.volatility_sessions if config.allocation == "inverse_volatility" else None
        periods = IndicatorPeriods(
            bollinger=(self.mean_period,),
            rsi=(self.rsi_period,) if self.rsi_period is not None else (),
            volatility=(self.risk_period,) if self.risk_period is not None else (),
        )
        backend = "cuda" if config.indicator_backend == "cuda" else "cpu"
        runner = IndicatorBatch(periods, backend)
        self.device = runner.device_name
        self.simulated = runner.simulated
        first_decision = market.previous_session(market.dates[0])
        first_index = bisect_left(market.sessions, first_decision)
        first_history = max(0, first_index - indicator_warmup(config, self.mean_period, self.rsi_period))
        last_decision = bisect_left(market.sessions, market.dates[-2])
        sessions = market.sessions[first_history:last_decision + 1]
        first = first_index - first_history
        self._dates = {day: index for index, day in enumerate(sessions[first:])}
        self._entries = []
        self._exits = {}
        self._last_decision = None
        # Bound temporary arrays as the number of historical sessions grows.
        bytes_per_ticker = 8 * (4 * len(sessions) + (len(runner.keys) + 4) * (len(sessions) - first))
        batch_size = min(2048, max(1, 256 * 1024 ** 2 // bytes_per_ticker))
        for symbols, prices in _price_batches(market, sessions, batch_size, runner.np):
            self._prepare_batch(symbols, prices, runner, first)

    def _prepare_batch(self, symbols, prices, runner, first):
        np, cfg = runner.np, self.config
        close, raw, volume = prices
        features = runner.calculate(close, first_output=first)
        liquidity = np.full(features["bollinger_mean", self.mean_period].shape, np.nan)
        _liquidity_kernel()(close, volume, cfg.liquidity_sessions, first, liquidity)
        close, raw = close[first:], raw[first:]
        mean = features["bollinger_mean", self.mean_period]
        if self.rsi_period is not None:
            rsi = features["rsi", self.rsi_period]
            entries = rsi_entry(close, mean, rsi, cfg.rsi_entry)
            exits = np.where(close <= mean, 1, np.where(np.isfinite(mean) & (rsi >= cfg.rsi_exit), 2, 0)).astype(np.uint8)
        else:
            spread = features["bollinger_std", self.mean_period]
            entries = bollinger_entry(close, mean, spread, cfg.bollinger_width)
            exits = (3 * bollinger_exit(close, mean, spread, cfg.bollinger_width)).astype(np.uint8)
        self._exits.update((ticker, exits[:, column]) for column, (ticker, _, _) in enumerate(symbols))
        entries &= (raw >= cfg.min_price) & np.isfinite(raw) & (liquidity >= cfg.min_average_dollar_volume)
        terms = tuple(term.lower() for term in cfg.category_terms)
        if terms:
            categories = [any(term in (category or "").lower() for term in terms) for _, _, category in symbols]
            entries &= np.asarray(categories, dtype=bool)[None, :]
        risk = features.get(("volatility", self.risk_period))
        if risk is not None:
            entries &= np.isfinite(risk) & (risk > 0)
        rows, columns = np.nonzero(entries)
        if not len(rows):
            return
        cells = rows, columns
        score = 100 - rsi[cells] if self.rsi_period is not None else (mean[cells] - close[cells]) / spread[cells]
        values = (score, raw[cells], liquidity[cells])
        if risk is not None:
            values += (risk[cells],)
        offsets = np.concatenate(([0], np.bincount(rows, minlength=close.shape[0]).cumsum()))
        self._entries.append(EntryBatch(symbols, offsets, columns.astype(np.int32), np.column_stack(values)))

    def trade_intents(self, market, asof, held):
        if asof not in self._dates:
            raise BacktestDataError("Indicator decision is outside the prepared benchmark sessions.")
        if self._last_decision is not None and asof < self._last_decision:
            raise ValueError("Indicator decisions must be evaluated in chronological order.")
        self._last_decision = asof
        day = self._dates[asof]
        held = set(held)
        reasons = ("", "rsi_trend_break", "rsi_recovery", "bollinger_upper_band")
        exits = {}
        for ticker in sorted(held):
            codes = self._exits.get(ticker)
            if codes is not None and codes[day]:
                exits[ticker] = reasons[codes[day]]
        entries = []
        for batch in self._entries:
            start, end = batch.offsets[day:day + 2]
            for column, values in zip(batch.columns[start:end], batch.values[start:end]):
                ticker, security_id, _ = batch.symbols[column]
                if ticker not in held:
                    risk = float(values[3]) if self.risk_period is not None else None
                    entries.append(Candidate(ticker, security_id, float(values[0]), float(values[1]), risk, float(values[2])))
        entries.sort(key=lambda item: (-item.score, item.security_id, item.ticker))
        return entries, exits

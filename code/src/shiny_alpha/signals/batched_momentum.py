"""Prepare point-in-time momentum features for scheduled decision sessions."""

from bisect import bisect_left
from functools import lru_cache
import math

from shiny_alpha.signals.base import Candidate
from shiny_alpha.signals.batched_indicators import EntryBatch, _price_batches
from shiny_alpha.signals.indicator_batch import indicator_runtime
from shiny_alpha.strategies.rebalance import is_month_end_close, scheduled_decision


def _momentum_cell(prices, valid, jobs, decision, ticker, liquidity, risk, limits, out):
    out[decision, ticker, 0] = math.nan
    asof, end, first = jobs[decision, 0], jobs[decision, 1], jobs[decision, 2]
    raw = prices[1, asof, ticker]
    if (not math.isfinite(raw) or raw < limits[0]
            or valid[asof + 1, ticker] - valid[first, ticker] != asof - first + 1
            or valid[asof + 1, ticker] - valid[asof - risk, ticker] != risk + 1):
        return
    turnover = 0.0
    for day in range(asof - liquidity + 1, asof + 1):
        price, volume = prices[0, day, ticker], prices[2, day, ticker]
        if not math.isfinite(price) or price <= 0 or not math.isfinite(volume) or volume < 0:
            return
        turnover += price * volume
    average = turnover / liquidity
    if average < limits[1]:
        return

    previous = prices[3, asof - risk, ticker]
    mean = squared = 0.0
    for offset in range(1, risk + 1):
        price = prices[3, asof - risk + offset, ticker]
        ratio = price / previous
        if not math.isfinite(ratio) or ratio <= 0:
            return
        change = math.log(ratio)
        delta = change - mean
        mean += delta / offset
        squared += delta * (change - mean)
        previous = price

    for column in range(3, jobs.shape[1]):
        start = jobs[decision, column]
        score = prices[3, end, ticker] / prices[3, start, ticker] - 1
        if not math.isfinite(score):
            return
        out[decision, ticker, column] = score
    out[decision, ticker, 0] = raw
    out[decision, ticker, 1] = math.sqrt(max(0.0, squared / (risk - 1))) * math.sqrt(252.0)
    out[decision, ticker, 2] = average


@lru_cache(maxsize=1)
def _cpu_momentum_kernel():
    from numba import njit, prange

    cell = njit(_momentum_cell)

    @njit(parallel=True)
    def scan(prices, valid, jobs, liquidity, risk, limits, out):
        tickers = prices.shape[2]
        for item in prange(jobs.shape[0] * tickers):
            cell(prices, valid, jobs, item // tickers, item % tickers, liquidity, risk, limits, out)

    return scan


class BatchedMomentumSignal:
    def __init__(self, config, market):
        backend = "cuda" if config.indicator_backend == "cuda" else "cpu"
        np, cuda, self.simulated, self.device = indicator_runtime(backend)
        days = [market.previous_session(market.dates[0])]
        days.extend(day for day, following in zip(market.dates, market.dates[1:])
                    if scheduled_decision(day, following, config.rebalance))
        last = market.dates[-1]
        if config.rebalance == "monthly" and is_month_end_close(last, market.next_session(last)):
            days.append(last)
        # The longest lookback's full history covers the shorter windows too.
        months = config.momentum_lookbacks
        if len(months) == 1:
            anchors = [[market.momentum_anchors(day, config)] for day in days]
        else:
            anchors = [[market.momentum_anchors(day, config, lookback_months=period) for period in months]
                       for day in days]
        starts = [min(start for start, _ in group) for group in anchors]
        warmup = max(config.volatility_sessions, config.liquidity_sessions - 1)
        windows = [market._bounds(day, warmup)[0] for day in days]
        first = min(min(windows), min(starts))
        sessions = market.sessions[bisect_left(market.sessions, first):bisect_left(market.sessions, days[-1]) + 1]
        indices = {day: index for index, day in enumerate(sessions)}
        jobs = np.asarray([(indices[day], indices[group[0][1]], indices[earliest],
                            *(indices[start] for start, _ in group))
                           for day, group, earliest in zip(days, anchors, starts)], dtype=np.int32)
        self._dates = {day: index for index, day in enumerate(days)}
        self._entries = []
        limits = np.asarray([config.min_price, config.min_average_dollar_volume], dtype=np.float64)
        if cuda is not None:
            from shiny_alpha.signals.indicator_cuda import scan_momentum
            jobs, limits = cuda.to_device(jobs), cuda.to_device(limits)
        terms = tuple(term.lower() for term in config.category_terms)
        # Bound memory independently of the number of securities in the snapshot.
        output_columns = 3 + len(months)
        bytes_per_ticker = 40 * len(sessions) + 8 * output_columns * len(days)
        batch_size = min(2048, max(1, 128 * 1024 ** 2 // bytes_per_ticker))
        for symbols, prices in _price_batches(market, sessions, batch_size, np, momentum=True):
            prices = np.ascontiguousarray(prices)
            adjusted = prices[3]
            valid = np.zeros((len(sessions) + 1, len(symbols)), dtype=np.int32)
            np.cumsum(np.isfinite(adjusted) & (adjusted > 0), axis=0, dtype=np.int32, out=valid[1:])
            shape = (len(days), len(symbols), output_columns)
            arguments = config.liquidity_sessions, config.volatility_sessions, limits
            if cuda is None:
                values = np.empty(shape)
                _cpu_momentum_kernel()(prices, valid, jobs, *arguments, values)
            else:
                threads = 128
                blocks = (len(days) * len(symbols) + threads - 1) // threads
                device_out = cuda.device_array(shape, dtype=np.float64)
                scan_momentum[blocks, threads](cuda.to_device(prices), cuda.to_device(valid),
                                              jobs, *arguments, device_out)
                values = device_out.copy_to_host()
            eligible = np.isfinite(values[:, :, 0])
            if terms:
                eligible &= [any(term in (category or "").lower() for term in terms)
                             for _, _, category in symbols]
            rows, columns = np.nonzero(eligible)
            offsets = np.concatenate(([0], np.bincount(rows, minlength=len(days)).cumsum()))
            self._entries.append(EntryBatch(symbols, offsets, columns.astype(np.int32), values[rows, columns]))

    def candidate_scores(self, asof):
        day = self._dates[asof]
        for batch in self._entries:
            start, end = batch.offsets[day:day + 2]
            for column, values in zip(batch.columns[start:end], batch.values[start:end]):
                ticker, security_id, _ = batch.symbols[column]
                raw, risk, liquidity, *scores = map(float, values)
                yield Candidate(ticker, security_id, scores[0], raw, risk, liquidity), scores

    def candidates(self, market, asof):
        entries = [item for item, _ in self.candidate_scores(asof)]
        entries.sort(key=lambda item: (-item.score, item.security_id, item.ticker))
        return entries

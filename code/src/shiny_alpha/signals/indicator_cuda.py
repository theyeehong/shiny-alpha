"""Optional CUDA target for the batched indicator scan."""

import warnings

from numba import cuda

from shiny_alpha.signals.batched_momentum import _momentum_cell
from shiny_alpha.signals.indicator_batch import _scan


# Small ticker batches and narrow lookups intentionally launch small grids.
warnings.filterwarnings(
    "ignore",
    message=r"Grid size \d+ will likely result in GPU under-utilization due to low occupancy\.$",
    module=r"numba\.cuda\.dispatcher$",
)

_scan_ticker = cuda.jit(device=True)(_scan)
_scan_momentum_cell = cuda.jit(device=True)(_momentum_cell)


@cuda.jit
def scan_indicators(closes, returns, jobs, first, out):
    item = cuda.grid(1)
    tickers = closes.shape[1]
    if item < jobs.shape[0] * tickers:
        job, ticker = item // tickers, item % tickers
        _scan_ticker(closes, returns, ticker, jobs[job, 0], jobs[job, 1], first, jobs[job, 2], out)


@cuda.jit
def scan_momentum(prices, valid, jobs, liquidity, risk, limits, out):
    item = cuda.grid(1)
    tickers = prices.shape[2]
    if item < jobs.shape[0] * tickers:
        _scan_momentum_cell(prices, valid, jobs, item // tickers, item % tickers, liquidity, risk, limits, out)

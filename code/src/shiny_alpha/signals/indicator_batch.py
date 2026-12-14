"""Batched indicator calculations for research, using a shared CPU/CUDA scan."""

from dataclasses import dataclass
from functools import lru_cache
import math


@dataclass(frozen=True)
class IndicatorPeriods:
    bollinger: tuple[int, ...] = (10, 20, 40)
    rsi: tuple[int, ...] = (7, 14, 21)
    volatility: tuple[int, ...] = (21, 63, 126)

    def __post_init__(self):
        for periods, minimum in ((self.bollinger, 2), (self.rsi, 2), (self.volatility, 2)):
            if any(type(period) is not int or period < minimum for period in periods):
                raise ValueError("Indicator periods must be integers of at least two sessions.")
            if len(periods) != len(set(periods)):
                raise ValueError("Indicator periods must be unique within each indicator.")
        if not (self.bollinger or self.rsi or self.volatility):
            raise ValueError("Specify at least one indicator period.")

    @property
    def warmup(self):
        return max((*self.bollinger, *(10 * period for period in self.rsi), *self.volatility))


def _scan(closes, returns, ticker, kind, period, first, plane, out):
    """Process one indicator/window and ticker in temporal order."""
    count = 0
    gain = loss = 0.0
    previous = math.nan
    series = returns if kind == 2 else closes
    for day in range(closes.shape[0]):
        value = series[day, ticker]
        output_day = day - first
        ready = output_day >= 0
        if ready:
            out[plane, output_day, ticker] = math.nan
            if kind == 0:
                out[plane + 1, output_day, ticker] = math.nan
        if not math.isfinite(value) or (kind != 2 and value <= 0):
            count = 0
            gain = loss = 0.0
            previous = math.nan
            continue
        if kind == 1:
            if math.isfinite(previous):
                change = value - previous
                up, down = max(change, 0.0), max(-change, 0.0)
                if count < period:
                    gain += up / period
                    loss += down / period
                    count += 1
                else:
                    gain += (up - gain) / period
                    loss += (down - loss) / period
            previous = value
            if ready and count == period:
                out[plane, output_day, ticker] = 50.0 if gain == loss == 0.0 else 100.0 * gain / (gain + loss)
            continue

        if count < period:
            count += 1
        if not ready or count < period:
            continue
        # Shift the window by one observation before taking its moments. This
        # avoids subtracting squared price levels in nearly flat windows and
        # leaves no rounding residue from observations outside the window.
        deviations = squared_deviations = 0.0
        for member in range(day - period + 1, day):
            difference = series[member, ticker] - value
            deviations += difference
            squared_deviations += difference * difference
        mean_offset = deviations / period
        variance = max(0.0, squared_deviations / period - mean_offset * mean_offset)
        if kind == 0:
            out[plane, output_day, ticker] = value + mean_offset
            out[plane + 1, output_day, ticker] = math.sqrt(variance)
        else:
            out[plane, output_day, ticker] = math.sqrt(variance * period / (period - 1)) * math.sqrt(252.0)


@lru_cache(maxsize=1)
def _cpu_kernel():
    from numba import njit, prange
    scan = njit(_scan)

    @njit(parallel=True)
    def kernel(closes, returns, jobs, first, out):
        tickers = closes.shape[1]
        for item in prange(jobs.shape[0] * tickers):
            job, ticker = item // tickers, item % tickers
            scan(closes, returns, ticker, jobs[job, 0], jobs[job, 1], first, jobs[job, 2], out)

    return kernel


def bollinger_bands(indicators, period, width=2.0):
    """Return lower and upper bands from an already computed period."""
    if not math.isfinite(width) or width <= 0:
        raise ValueError("Bollinger width must be finite and positive.")
    center = indicators["bollinger_mean", period]
    offset = width * indicators["bollinger_std", period]
    return center - offset, center + offset


def indicator_runtime(backend):
    if backend not in {"cpu", "cuda"}:
        raise ValueError("Choose the CPU or CUDA indicator backend.")
    try:
        import numpy as np
        # Numba-CUDA registers a compiler overload for this alias on launch.
        if backend == "cuda" and not hasattr(np, "row_stack"):
            raise RuntimeError(
                f"The Numba-CUDA backend requires NumPy below 2.5 (found {np.__version__}). "
                'Run python -m pip install -e ".[research,indicator-cuda]" in the project venv.'
            )
        import numba
        if backend == "cuda":
            import numba_cuda  # noqa: F401  Require the standalone target and its runtime.
            from numba import cuda
    except ImportError as error:
        extra = "indicator-cuda" if backend == "cuda" else "indicators"
        raise RuntimeError(f'Install the optional dependencies with python -m pip install -e ".[{extra}]".') from error
    if backend == "cpu":
        return np, None, False, f"{numba.get_num_threads()} CPU threads"
    simulated = bool(numba.config.ENABLE_CUDASIM)
    if not simulated:
        try:
            from cuda.bindings import driver  # noqa: F401
        except ImportError as error:
            raise RuntimeError(f"The NVIDIA CUDA driver bindings could not load: {error}") from error
    if not cuda.is_available():
        raise RuntimeError("CUDA is unavailable. Check GPU visibility with nvidia-smi in your shell.")
    name = "CUDA simulator" if simulated else cuda.get_current_device().name
    return np, cuda, simulated, name.decode() if isinstance(name, bytes) else name


class IndicatorBatch:
    """Reusable period grid and CPU/GPU runners for session-by-ticker close matrices."""

    def __init__(self, periods: IndicatorPeriods, backend: str):
        self.np, self.cuda, self.simulated, self.device_name = indicator_runtime(backend)
        self.backend = backend
        self.keys = []
        jobs = []
        for kind, windows, keys in ((0, periods.bollinger, ("bollinger_mean", "bollinger_std")),
                                    (1, periods.rsi, ("rsi",)),
                                    (2, periods.volatility, ("volatility",))):
            for period in windows:
                jobs.append((kind, period, len(self.keys)))
                self.keys.extend((key, period) for key in keys)
        self.jobs = self.np.asarray(jobs, dtype=self.np.int32)
        if backend == "cuda":
            from shiny_alpha.signals.indicator_cuda import scan_indicators
            self.kernel = scan_indicators
            self.device_jobs = self.cuda.to_device(self.jobs)
        else:
            self.kernel = _cpu_kernel()

    def calculate(self, closes, *, first_output=0):
        """Return one session-by-ticker array per (indicator, window) key."""
        np = self.np
        closes = np.ascontiguousarray(closes, dtype=np.float64)
        if (closes.ndim != 2 or not closes.shape[1] or type(first_output) is not int
                or not 0 <= first_output < closes.shape[0]):
            raise ValueError("Provide a nonempty session-by-ticker matrix and a valid first output session.")
        returns = np.full(closes.shape, np.nan)
        if any(key[0] == "volatility" for key in self.keys):
            current, previous = closes[1:], closes[:-1]
            valid = np.isfinite(current) & np.isfinite(previous) & (current > 0) & (previous > 0)
            with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
                np.divide(current, previous, out=returns[1:], where=valid)
                np.log(returns[1:], out=returns[1:], where=valid)
        shape = (len(self.keys), closes.shape[0] - first_output, closes.shape[1])
        if self.backend == "cpu":
            out = np.empty(shape, dtype=np.float64)
            self.kernel(closes, returns, self.jobs, first_output, out)
        else:
            device_out = self.cuda.device_array(shape, dtype=np.float64)
            size = self.jobs.shape[0] * closes.shape[1]
            threads = 128
            self.kernel[(size + threads - 1) // threads, threads](
                self.cuda.to_device(closes), self.cuda.to_device(returns),
                self.device_jobs, first_output, device_out,
            )
            out = device_out.copy_to_host()
        return dict(zip(self.keys, out))

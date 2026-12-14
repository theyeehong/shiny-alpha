"""Run a parameter grid over local price history and measure compute separately from reads."""

from bisect import bisect_left
from datetime import date
from itertools import groupby
from time import perf_counter

from shiny_alpha.signals.indicator_batch import IndicatorBatch


def _price_batches(connection, sessions, batch_size, np):
    connection.execute("CREATE OR REPLACE TEMP TABLE indicator_bench_sessions(position INTEGER, date DATE PRIMARY KEY)")
    connection.executemany("INSERT INTO indicator_bench_sessions VALUES (?, ?)", enumerate(sessions))
    cursor = connection.execute(
        "SELECT ticker, position, close FROM stocks JOIN indicator_bench_sessions USING(date) "
        "WHERE date BETWEEN ? AND ? ORDER BY ticker, position",
        [sessions[0], sessions[-1]],
    )

    def rows():
        while block := cursor.fetchmany(50_000):
            yield from block

    closes = np.full((len(sessions), batch_size), np.nan)
    tickers = []
    for ticker, history in groupby(rows(), key=lambda row: row[0]):
        _, positions, values = zip(*history)
        if len(positions) != len(set(positions)):
            raise ValueError(f"Duplicate input price for {ticker} in the indicator calendar.")
        closes[positions, len(tickers)] = values
        tickers.append(ticker)
        if len(tickers) == batch_size:
            yield tickers, closes
            closes = np.full((len(sessions), batch_size), np.nan)
            tickers = []
    if tickers:
        yield tickers, closes[:, :len(tickers)]


def benchmark_indicators(connection, start: date, end: date, periods, *, backend="cpu",
                         benchmark="SPY", batch_size=512):
    if start > end or batch_size < 1:
        raise ValueError("Specify an ordered date range and a positive ticker batch size.")
    if backend not in {"cpu", "cuda", "both"}:
        raise ValueError("Choose CPU, CUDA or both indicator backends.")
    begin = perf_counter()
    sessions = [row[0] for row in connection.execute(
        "SELECT date FROM funds WHERE ticker=? AND date<=? ORDER BY date", [benchmark, end]
    ).fetchall()]
    leading = bisect_left(sessions, start)
    if leading == len(sessions):
        raise ValueError(f"No {benchmark} benchmark sessions in the requested interval.")
    offset = max(0, leading - periods.warmup)
    sessions = sessions[offset:]
    first = leading - offset
    backends = ("cpu", "cuda") if backend == "both" else (backend,)
    runners = {name: IndicatorBatch(periods, name) for name in backends}
    if any(runner.simulated for runner in runners.values()):
        raise ValueError("Disable NUMBA_ENABLE_CUDASIM to benchmark a physical GPU.")
    np = next(iter(runners.values())).np
    counts = {name: {f"{key}:{period}": 0 for key, period in runner.keys}
              for name, runner in runners.items()}
    warmup, timing = {}, dict.fromkeys(backends, 0.0)
    for name, runner in runners.items():
        t = perf_counter()
        runner.calculate(np.tile(np.arange(1, 9)[:, None], (1, 1024)))
        warmup[name] = perf_counter() - t
    # Limit output-plane allocation per batch as the date and period grids grow.
    planes = len(next(iter(runners.values())).keys)
    bytes_per_ticker = (2 * len(sessions) + planes * (len(sessions) - first)) * 8
    batch_size = min(batch_size, max(1, 256 * 1024 ** 2 // bytes_per_ticker))
    started_reads = perf_counter()
    count_valid_and_compare = 0.0
    tickers = 0
    for symbols, closes in _price_batches(connection, sessions, batch_size, np):
        tickers += len(symbols)
        results = {}
        for name, runner in runners.items():
            t = perf_counter()
            results[name] = runner.calculate(closes, first_output=first)
            timing[name] += perf_counter() - t
        t = perf_counter()
        if backend == "both":
            for key, cpu in results["cpu"].items():
                gpu = results["cuda"][key]
                agrees = np.isclose(cpu, gpu, atol=1e-9, rtol=1e-8, equal_nan=True)
                if not agrees.all():
                    row, column = np.unravel_index(agrees.argmin(), agrees.shape)
                    raise ValueError(
                        f"CPU and CUDA differ for {key[0]} ({key[1]} sessions) for "
                        f"{symbols[column]} on {sessions[first + row]}: "
                        f"CPU {cpu[row, column]:.17g}, CUDA {gpu[row, column]:.17g}."
                    )
        for name, output in results.items():
            for (key, period), values in output.items():
                counts[name][f"{key}:{period}"] += int(np.count_nonzero(np.isfinite(values)))
        count_valid_and_compare += perf_counter() - t
    if not tickers:
        raise ValueError("No stock price rows in the selected benchmark calendar.")
    return {
        "benchmark": benchmark, "first_session": sessions[first].isoformat(),
        "last_session": sessions[-1].isoformat(), "sessions": len(sessions) - first,
        "warmup_sessions": first, "tickers_with_input_prices": tickers, "batch_size": batch_size,
        "parameters": {"bollinger": periods.bollinger, "rsi": periods.rsi, "volatility": periods.volatility},
        "devices": {name: runner.device_name for name, runner in runners.items()},
        "warmup_compute_seconds": warmup, "compute_seconds": timing,
        "read_and_batch_seconds": max(0.0, perf_counter() - started_reads - sum(timing.values()) - count_valid_and_compare),
        "validation_seconds": count_valid_and_compare, "total_seconds": perf_counter() - begin,
        "valid_values": counts,
        "parity": "passed" if backend == "both" else "single backend",
        "cuda_compute_speedup": timing["cpu"] / timing["cuda"] if backend == "both" else None,
    }

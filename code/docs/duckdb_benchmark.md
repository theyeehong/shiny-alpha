# Benchmark DuckDB threads and memory

From `code/` with your normal WSL venv active:

```bash
NUMBA_NUM_THREADS=8 python benchmark_duckdb.py "$SNAPSHOT_ID"
```

This runs six backtests: 8, 12, and 24 DuckDB threads crossed with
8 GB and 10 GB. The default workload is 2024 S&P 500 composite momentum with
equal weights, compound sizing, ridge, and CUDA. The script pins the FRED
snapshot at launch and keeps the same indicator backend and environment.

```bash
# Start with only two trials, changing one setting.
NUMBA_NUM_THREADS=8 python benchmark_duckdb.py "$SNAPSHOT_ID" \
  --threads 8 24 --memory 8GB

# Repeat the finalists to compare median wall time.
NUMBA_NUM_THREADS=8 python benchmark_duckdb.py "$SNAPSHOT_ID" \
  --threads 8 24 --memory 8GB 10GB --repeats 3
```

Use `--start` and `--end` for a different date range, `--universe all` for
a larger workload, or `--dry-run` to print the commands. Run with
`--macro-regime off` to benchmark without FRED data.

See `data/experiments/duckdb_benchmarks/<id>/summary.csv` for the wall time
ranking, `trials.csv` for stage timings and optionally sampled peak process
RSS, and the trial logs for errors. RSS measures the whole process, not
DuckDB alone or GPU memory. Failed trials and runs with different source
provenance or different order/equity ledgers are excluded from the ranking.
The benchmark runs configurations sequentially in a shuffled order. It
does not clear disk caches between trials, so repeat close results and avoid
running other heavy jobs during the comparison.

Each trial saves its normal backtest ledgers. PDFs, Telegram messages, and
reuse of previous portfolios are disabled. The script makes no changes to
the default thread and memory settings.

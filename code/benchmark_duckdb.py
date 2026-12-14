"""Compare DuckDB resource settings on a fixed composite momentum backtest."""

import argparse
import csv
from datetime import date, datetime, timezone
from hashlib import file_digest
from itertools import product
import json
from pathlib import Path
import random
import re
import shlex
from statistics import median
import subprocess
import sys
from time import perf_counter
from urllib.parse import unquote, urlsplit
from uuid import uuid4


def write_csv(path, rows):
    fields = dict.fromkeys(key for row in rows for key in row)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def result_signature(folder, manifest):
    inputs = tuple(manifest.get(key) for key in (
        "normalized_manifest_sha256", "research_check_sha256", "fee_profile_sha256",
        "outcome_overrides_sha256", "macro_inputs", "otc_notices", "action_reviews",
        "settlement_reviews", "fx_reference",
    ))
    config = {key: value for key, value in manifest["configuration"].items()
              if key not in {"threads", "memory_limit"}}
    hashes = []
    for filename in ("orders.csv", "equity.csv"):
        with (folder / filename).open("rb") as stream:
            hashes.append(file_digest(stream, "sha256").hexdigest())
    return inputs, config, manifest.get("runtime", {}).get("code_sha256"), hashes


def run_trial(command, runs, log, threads, memory, repeat):
    before = {p.name for p in runs.iterdir()} if runs.is_dir() else set()
    started = perf_counter()
    completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    elapsed = perf_counter() - started
    log.write_text(shlex.join(command) + "\n\n" + completed.stdout + "\n" + completed.stderr, encoding="utf-8")
    row = {"threads": threads, "memory_limit": memory, "repeat": repeat, "status": "failed",
           "wall_seconds": round(elapsed, 6), "exit_code": completed.returncode, "run": "",
           "log": log.name, "error": ""}
    # The CLI prints a Windows display URI under WSL. Open the matching
    # run under the native path, without trying to translate the drive.
    folder = None
    for line in reversed(completed.stdout.splitlines()):
        if not line.startswith("file:"):
            continue
        run_id = unquote(urlsplit(line).path.rstrip("/").rsplit("/", 1)[-1])
        if re.fullmatch(r"\d{8}T\d{6}Z_[a-f0-9]{8}", run_id) and run_id not in before:
            if (runs / run_id / "manifest.json").is_file():
                folder = runs / run_id
                row["run"] = run_id
                break
    if completed.returncode != 0 or folder is None:
        row["error"] = completed.stderr.strip().splitlines()[-1] if completed.stderr.strip() else (
            "Could not identify a fresh saved backtest run." if folder is None else "Backtest failed.")
        return row, None
    try:
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        config = manifest["configuration"]
        if (manifest["status"] != "complete" or config["threads"] != threads
                or str(config["memory_limit"]).upper() != memory):
            raise ValueError("Saved run did not complete with the requested DuckDB settings.")
        profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
        row["backtest_seconds"] = profile["elapsed_seconds"]
        rss = profile.get("sampled_peak_process_rss_bytes")
        row["sampled_peak_rss_gib"] = round(rss / 2**30, 3) if rss is not None else None
        for stage in profile["stages"]:
            row[f"stage_{stage['stage']}_s"] = stage["seconds"]
        for step in profile.get("simulation_breakdown", {}).get("steps", []):
            row[f"simulation_{step['step']}_s"] = step["seconds"]
        signature = result_signature(folder, manifest)
    except (KeyError, OSError, ValueError, TypeError) as error:
        row["error"] = f"Could not verify saved trial: {error}"
        return row, None
    row["status"] = "ok"
    return row, signature


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", help="Sharadar snapshot ID")
    parser.add_argument("--start", type=date.fromisoformat, default=date(2024, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2024, 12, 31))
    parser.add_argument("--threads", type=int, nargs="+", default=[8, 12, 24])
    parser.add_argument("--memory", nargs="+", default=["8GB", "10GB"])
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--universe", choices=("all", "sp500"), default="sp500")
    parser.add_argument("--indicator-backend", choices=("cpu", "batched_cpu", "cuda"), default="cuda")
    parser.add_argument("--macro-regime", choices=("off", "observed", "ridge"), default="ridge")
    parser.add_argument("--fred-snapshot", help="Default: pin the published FRED snapshot at launch")
    parser.add_argument("--experiment", type=Path, help="Optional composite momentum TOML profile")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", args.snapshot):
        parser.error("Provide a snapshot ID, not a path.")
    if args.start >= args.end or args.repeats < 1 or not all(1 <= n <= 64 for n in args.threads):
        parser.error("Require start < end, at least one repeat and 1-64 threads.")
    args.memory = [limit.upper() for limit in args.memory]
    if not all(re.fullmatch(r"[1-9][0-9]*(?:\.[0-9]+)?(?:MB|GB)", limit) for limit in args.memory):
        parser.error("Memory limits must look like 8GB or 512MB.")
    if args.fred_snapshot and args.macro_regime == "off":
        parser.error("--fred-snapshot requires --macro-regime observed or ridge.")

    root = Path(__file__).resolve().parent.parent
    if args.macro_regime != "off" and args.fred_snapshot is None:
        pointer = root / "data/catalog/fred_current.json"
        if not pointer.is_file():
            parser.error("No published FRED snapshot. Run shiny-alpha fred-pipeline or use --macro-regime off.")
        args.fred_snapshot = json.loads(pointer.read_text(encoding="utf-8"))["snapshot"]
    base = [sys.executable, "-m", "shiny_alpha.interfaces.cli", "--project-root", str(root),
            "backtest", args.snapshot, "--strategy", "composite_momentum", "--allocation", "equal_weight",
            "--sizing", "compound", "--universe", args.universe, "--start", args.start.isoformat(),
            "--end", args.end.isoformat(), "--indicator-backend", args.indicator_backend,
            "--macro-regime", args.macro_regime, "--no-pdf", "--no-telegram"]
    if args.fred_snapshot:
        base += ["--fred-snapshot", args.fred_snapshot]
    if args.experiment:
        base += ["--experiment", str(args.experiment.resolve())]

    pairs = list(product(dict.fromkeys(args.threads), dict.fromkeys(args.memory)))
    output = root / "data/experiments/duckdb_benchmarks" / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ_") + uuid4().hex[:8])
    runs = root / "data/experiments/backtests" / args.snapshot
    rng, trials = random.Random(1729), []
    reference = None
    total = args.repeats * len(pairs)
    if not args.dry_run:
        output.mkdir(parents=True)
        print(f"Benchmark output: {output.resolve().as_uri()}", flush=True)
    for repeat in range(1, args.repeats + 1):
        batch = pairs[:]
        rng.shuffle(batch)
        for threads, memory in batch:
            command = [*base, "--threads", str(threads), "--memory-limit", memory]
            if args.dry_run:
                print(shlex.join(command))
                continue
            index = len(trials) + 1
            print(f"[{index}/{total}] {threads} threads, {memory} (repeat {repeat})", flush=True)
            row, signature = run_trial(command, runs, output / f"trial-{index:03d}.log", threads, memory, repeat)
            if signature is not None:
                if reference is None:
                    reference = signature
                elif signature != reference:
                    row.update(status="different_results", error="Inputs or order/equity ledgers differ from the first completed trial.")
            trials.append(row)
            write_csv(output / "trials.csv", trials)
            print(f"  {row['wall_seconds']:.2f}s | {row['status']}"
                  + (f" | {row['error']}" if row["error"] else ""), flush=True)
    if args.dry_run:
        return 0
    summary = []
    for threads, memory in pairs:
        rows = [row for row in trials if (row["threads"], row["memory_limit"]) == (threads, memory)]
        times = [row["wall_seconds"] for row in rows if row["status"] == "ok"]
        summary.append({"threads": threads, "memory_limit": memory, "comparable_runs": len(times),
                        "expected_runs": args.repeats,
                        "median_wall_seconds": round(median(times), 6) if times else None})
    complete = [row for row in summary if row["comparable_runs"] == args.repeats]
    complete.sort(key=lambda row: row["median_wall_seconds"])
    write_csv(output / "summary.csv", complete + [row for row in summary if row not in complete])
    if complete:
        best = complete[0]
        print(f"Fastest comparable setting: {best['threads']} threads, {best['memory_limit']} "
              f"({best['median_wall_seconds']:.2f}s median).")
    print(f"Summary: {(output / 'summary.csv').resolve().as_uri()}")
    return 0 if len(complete) == len(pairs) else 1


if __name__ == "__main__":
    raise SystemExit(main())

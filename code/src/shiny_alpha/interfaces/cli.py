"""Downloads and credential-free local audit/normalization commands."""

import argparse
import csv
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import shlex
import sys

from shiny_alpha.backtest.config import MACRO_REGIMES
from shiny_alpha.core.config import DownloadSettings, load_env
from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import download_snapshot, new_run_id, validate_header, write_json
from shiny_alpha.data.providers.sharadar import TABLES, ProviderError, SharadarClient
from shiny_alpha.portfolio.construction import allocation_names
from shiny_alpha.portfolio.selection import SELECTION_METHODS
from shiny_alpha.strategies.registry import strategy_names
from shiny_alpha.universe.selection import universe_names
from shiny_alpha.interfaces.system_cli import add_system_commands, handle_system_command, COMMANDS
from shiny_alpha.core.settings import ProcessingSettings
from shiny_alpha.reporting.telegram import (
    TelegramDeliveryError, TelegramSettings, send_backtest_message, send_backtest_pdfs,
)


def _backtest_command(argv):
    threads = os.environ.get("NUMBA_NUM_THREADS", "")
    words = ([f"NUMBA_NUM_THREADS={threads}"] if threads.isascii() and threads.isdecimal() else [])
    words.extend(shlex.quote(arg) for arg in ("shiny-alpha", *argv))
    lines = [words[0]]
    for word in words[1:]:
        if len(lines[-1]) + len(word) > 85:
            lines.append("  " + word)
        else:
            lines[-1] += " " + word
    return " \\\n".join(lines)


def _send_reports(paths, folder, reports, manifest, *, required=False):
    settings = TelegramSettings.from_environment(paths.code / ".env")
    if settings is None:
        if required:
            raise TelegramDeliveryError("Set the Telegram bot token and chat ID in code/.env or the shell.")
        return
    command = manifest.get("command_line") or f"Backtest command was not recorded for run {folder.name}."
    send_backtest_pdfs(settings, reports, command=command, caption=f"Shiny Alpha backtest | {folder.name}")


def _notify_backtest_error(paths, args, command, message, run=None):
    if args.no_telegram:
        return
    try:
        settings = TelegramSettings.from_environment(paths.code / ".env")
        if settings is not None:
            identifier = f"Run {run}" if run else f"Snapshot {args.snapshot}"
            send_backtest_message(settings, f"{message}\n{identifier}\n\n{command}")
    except TelegramDeliveryError as error:
        print(f"Telegram: {error}", file=sys.stderr)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="shiny-alpha")
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--config", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    add_system_commands(commands)
    commands.add_parser("plan", help="Show paths and configured tables without network access")
    commands.add_parser("status", help="Check bulk-file metadata; this does not certify full-history entitlement")
    download = commands.add_parser("download", help="Download and validate full-history bulk archives")
    download.add_argument("--resume", metavar="RUN_ID")
    download.add_argument("--tables", nargs="+", choices=sorted(TABLES))
    commands.add_parser("sample", help="Download five AAPL rows per core table using the public sample key")
    audit_command = commands.add_parser("audit", help="Audit a local snapshot without credentials or network")
    audit_command.add_argument("snapshot", help="The raw snapshot run ID")
    audit_command.add_argument("--require-all", action="store_true", help="Require all 14 Bundle tables")
    normalize_command = commands.add_parser("normalize", help="Convert a passing audited snapshot to Parquet and catalog")
    normalize_command.add_argument("snapshot")
    normalize_command.add_argument("--memory-limit")
    normalize_command.add_argument("--threads", type=int)
    catalog_command = commands.add_parser("catalog", help="Rebuild catalog for the latest completed normalization")
    catalog_command.add_argument("snapshot")
    research_command = commands.add_parser("research-check", help="Check normalized price, identity and corporate-action consistency")
    research_command.add_argument("snapshot")
    research_command.add_argument("--benchmark", default="SPY")
    research_command.add_argument("--verify-hashes", action="store_true")
    research_command.add_argument("--memory-limit")
    research_command.add_argument("--threads", type=int)
    backtest_command = commands.add_parser("backtest", help="Run a saved-data long-only research backtest")
    backtest_command.add_argument("snapshot")
    backtest_command.add_argument("--experiment", type=Path, help="Override the selected strategy's registered experiment template")
    backtest_command.add_argument("--allocation", choices=allocation_names(), required=True)
    backtest_command.add_argument("--selection", choices=SELECTION_METHODS,
                                  help="Pick by strategy rank (default) or lowest-variance subset of the shortlist")
    backtest_command.add_argument("--universe", choices=universe_names(), required=True, help="Required candidate universe; all preserves existing eligibility filters")
    backtest_command.add_argument("--strategy", choices=strategy_names(), required=True, help="Required registered strategy")
    backtest_command.add_argument("--macro-regime", choices=MACRO_REGIMES,
                                  help="Optional defensive sector filter for stock strategies")
    backtest_command.add_argument("--cash-policy", choices=("off", "yield_curve", "yield_curve_credit"),
                                  help="Cash targets for monthly compound momentum, with an optional credit-spread overlay")
    backtest_command.add_argument("--fred-snapshot", help="Pin a FRED/ALFRED snapshot instead of using the current one")
    backtest_command.add_argument("--indicator-backend", choices=("cpu", "batched_cpu", "cuda"),
                                  help="Feature calculation backend for momentum, composite momentum, RSI and Bollinger")
    backtest_command.add_argument("--start", help="Optional YYYY-MM-DD override")
    backtest_command.add_argument("--end", help="Optional YYYY-MM-DD override")
    backtest_command.add_argument("--memory-limit", help="Override experiment/runtime processing settings")
    backtest_command.add_argument("--threads", type=int, help="Override experiment/runtime processing settings")
    backtest_command.add_argument("--name", help="Human-readable experiment name")
    backtest_command.add_argument("--tag", action="append", help="Repeatable experiment tag")
    backtest_command.add_argument("--note", help="Experiment notes")
    backtest_command.add_argument("--cost-scenario", choices=("standard", "no_trading_costs"), default="standard")
    backtest_command.add_argument('--sizing',choices=('both','compound','fixed_notional'),
                                  help='Overnight defaults to both. Equity strategies default to compound. Fixed equity entries each use the same USD budget.')
    backtest_command.add_argument('--daily-budget',type=float,help='Fee-inclusive whole-share budget for each fixed-notional close; default USD 1000')
    backtest_command.add_argument('--entry-budget', type=float,
                                  help='Fee-inclusive whole-share budget per new position in fixed-notional mode; default USD 1000')
    backtest_command.add_argument("--no-pdf", action="store_true", help="Save ledgers and metrics without generating or sending PDFs")
    backtest_command.add_argument("--resume", action="store_true",
                                  help="Reuse compatible completed portfolios and rerun any unfinished or affected portfolios")
    backtest_command.add_argument("--no-dashboard", action="store_true", help=argparse.SUPPRESS)
    backtest_command.add_argument("--no-telegram", action="store_true", help="Save PDFs locally without sending them")
    report_command = commands.add_parser("report", help="Create PDFs from a saved completed backtest")
    report_command.add_argument("snapshot")
    report_command.add_argument("--run", default="latest", help="Experiment ID; default selects the latest completed run")
    report_command.add_argument("--output", type=Path, help="Optional performance PDF destination; the other PDFs are saved alongside it")
    report_command.add_argument("--telegram", action="store_true", help="Send the generated PDFs to the configured Telegram chat")
    dashboard_command = commands.add_parser("dashboard", help="Open the local interactive research dashboard over saved experiments")
    dashboard_command.add_argument("snapshot", nargs="?")
    dashboard_command.add_argument("--run", default="latest")
    dashboard_command.add_argument("--port", type=int)
    dashboard_command.add_argument("--no-browser", action="store_true")
    dashboard_command.add_argument("--stop", action="store_true", help="Stop only this project's managed dashboard process")
    args = parser.parse_args(argv)
    try:
        paths = ProjectPaths.discover(args.project_root)
        # Local processing neither reads .env nor constructs any API client.
        if args.command in COMMANDS:
            return handle_system_command(args, paths)
        if args.command in {"normalize", "research-check"}:
            runtime = ProcessingSettings.load(paths)
            args.memory_limit = args.memory_limit if args.memory_limit is not None else runtime.memory_limit
            args.threads = args.threads if args.threads is not None else runtime.threads
        if args.command == "dashboard":
            from shiny_alpha.dashboard.launcher import launch_dashboard, stop_dashboard
            if args.stop:
                stop_dashboard(paths)
            else:
                selected_run = None
                if args.snapshot:
                    from shiny_alpha.reporting.analysis import select_backtest
                    selected_run = select_backtest(paths, args.snapshot, args.run).name
                elif args.run != "latest":
                    raise ValueError("Specify a snapshot when selecting a dashboard experiment ID.")
                launch_dashboard(paths, args.snapshot, selected_run, port=args.port, open_browser=not args.no_browser)
            return 0
        if args.command == "report":
            from shiny_alpha.reporting.analysis import select_backtest
            from shiny_alpha.reporting.pdf import create_backtest_pdfs
            folder = select_backtest(paths, args.snapshot, args.run)
            reports = create_backtest_pdfs(paths, args.snapshot, folder.name, args.output,
                                           emit=lambda line: print(line, flush=True))
            if args.telegram:
                manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
                _send_reports(paths, folder, reports, manifest, required=True)
            return 0
        if args.command == "backtest":
            from datetime import date
            from shiny_alpha.backtest.config import BacktestConfig
            from shiny_alpha.backtest.run import run_backtest
            from shiny_alpha.strategies.registry import strategy_definition
            experiment = args.experiment or Path(strategy_definition(args.strategy).default_experiment)
            changes = {name: getattr(args, name) for name in ("universe", "strategy", "allocation", "selection")
                       if getattr(args, name) is not None}
            if args.indicator_backend is not None:
                changes["indicator_backend"] = args.indicator_backend
            if args.macro_regime is not None:
                changes["macro_regime"] = args.macro_regime
            if args.cash_policy is not None:
                changes["cash_policy"] = args.cash_policy
            changes.update({name: date.fromisoformat(getattr(args, name)) for name in ("start", "end") if getattr(args, name)})
            changes.update({name: getattr(args, name) for name in ("memory_limit", "threads") if getattr(args, name) is not None})
            if args.daily_budget is not None:changes['daily_budget']=args.daily_budget
            if args.entry_budget is not None:changes['entry_budget']=args.entry_budget
            config = BacktestConfig.load(paths.code / experiment, ProcessingSettings.load(paths),
                                         overrides=changes, macro_dir=paths.code / "configs/macro")
            strategy = strategy_definition(config.strategy)
            overnight = strategy.execution_model == "close_to_open"
            if args.sizing is not None and not strategy.supports_sizing:
                raise ValueError("Sizing selection applies to momentum, composite momentum, RSI, Bollinger and overnight strategies.")
            if args.resume and (overnight or not strategy.supports_sizing):
                raise ValueError("--resume requires an equity strategy with selectable sizing.")
            if args.daily_budget is not None and not overnight:
                raise ValueError("--daily-budget applies to overnight strategies.")
            if args.entry_budget is not None and not (
                strategy.supports_sizing and not overnight and (args.sizing in {"both", "fixed_notional"}
                                                or (args.sizing is None and config.sizing_mode == "fixed_notional"))
            ):
                raise ValueError("--entry-budget requires a supported equity strategy with fixed-notional sizing.")
            command = _backtest_command(argv)
            options = {"command_line": command}
            if args.fred_snapshot is not None:
                if not config.uses_fred:
                    raise ValueError("--fred-snapshot requires an enabled macro regime or yield-curve cash policy.")
                options["fred_snapshot"] = args.fred_snapshot
            if args.cost_scenario != "standard":
                options["cost_scenario"] = args.cost_scenario
            if args.name is not None or args.tag is not None or args.note is not None:
                options["run_metadata"] = {"name": args.name, "tags": args.tag, "notes": args.note}
            runner=run_backtest
            if strategy.supports_sizing:
                from shiny_alpha.backtest.sizing import run_sizing_backtests
                runner=run_sizing_backtests
                options['sizing']=args.sizing or ('both' if overnight else config.sizing_mode)
                if args.resume:
                    options["resume"] = True
            if not args.no_pdf:
                from shiny_alpha.reporting.pdf import ensure_pdf_support
                ensure_pdf_support()
            try:
                def emit_run_message(line):
                    if args.resume and line.startswith(("Reusing ", "Running ")):
                        print(line, file=sys.stderr, flush=True)

                result = runner(paths, args.snapshot, config, emit=emit_run_message, generate_pdf=False, **options)
            except (OSError, RuntimeError, ValueError) as error:
                _notify_backtest_error(paths, args, command, f"Backtest error: {error}")
                raise
            manifest = json.loads(result.read_text(encoding="utf-8"))
            print(paths.get_display_uri(result.parent), flush=True)
            if manifest["status"] != "complete":
                message = f"Backtest stopped: {manifest.get('error', 'See the saved diagnostics.')}"
                print(message, file=sys.stderr)
                _notify_backtest_error(paths, args, command, message, result.parent.name)
                return 1
            if args.no_pdf:
                return 0
            from shiny_alpha.reporting.pdf import create_backtest_pdfs
            retry = f"shiny-alpha report {args.snapshot} --run {result.parent.name}"
            try:
                reports = create_backtest_pdfs(paths, args.snapshot, result.parent.name, emit=lambda line: None)
            except Exception as error:
                message = f"Backtest saved. PDF generation failed ({type(error).__name__}: {error})."
                print(f"{message} To retry, use {retry}.", file=sys.stderr)
                _notify_backtest_error(paths, args, command, message, result.parent.name)
                return 2
            if not args.no_telegram:
                try:
                    _send_reports(paths, result.parent, reports, manifest)
                except (OSError, TelegramDeliveryError) as error:
                    print(f"Backtest saved. Telegram: {error} To resend, use {retry} --telegram.", file=sys.stderr)
                    return 2
            return 0
        if args.command == "research-check":
            from shiny_alpha.research.readiness import research_check
            report = research_check(paths, args.snapshot, args.benchmark, args.verify_hashes,
                                    args.memory_limit, args.threads,
                                    emit=lambda line: print(line, flush=True))
            return 0 if json.loads(report.read_text(encoding="utf-8"))["status"] == "passed" else 1
        if args.command == "audit":
            from shiny_alpha.data.validation import audit_snapshot
            report = audit_snapshot(paths, args.snapshot, args.require_all,
                                    emit=lambda line: print(line, flush=True))
            return 0 if json.loads(report.read_text(encoding="utf-8"))["status"] == "passed" else 1
        if args.command == "normalize":
            from shiny_alpha.data.normalization import normalize_snapshot
            from shiny_alpha.data.storage.catalog import build_catalog
            normalize_snapshot(paths, args.snapshot, args.memory_limit, args.threads,
                               emit=lambda line: print(line, flush=True))
            build_catalog(paths, args.snapshot, emit=lambda line: print(line, flush=True))
            return 0
        if args.command == "catalog":
            from shiny_alpha.data.storage.catalog import build_catalog
            build_catalog(paths, args.snapshot, emit=lambda line: print(line, flush=True))
            return 0
        load_env(paths.code / ".env")
        settings = DownloadSettings.load(args.config or paths.code / "configs/data/sharadar.toml")
        if getattr(args, "tables", None):
            settings = replace(settings, tables=tuple(args.tables))
        if not set(settings.tables) <= TABLES:
            raise ValueError("Configuration contains an unknown Sharadar table.")
        if args.command == "plan":
            print(json.dumps({"provider": "sharadar_direct", "history": settings.history,
                              "tables": settings.tables, "raw_directory": str(paths.raw),
                              "raw_uri": paths.get_uri(paths.raw),
                              "raw_display_uri": paths.get_display_uri(paths.raw),
                              "credential_present": bool(os.getenv("SHARADAR_API_KEY", "").strip())}, indent=2))
            return 0
        if args.command == "sample":
            client = SharadarClient("test-api-key", settings)
            folder = paths.raw / "sharadar/samples" / new_run_id()
            folder.mkdir(parents=True)
            manifest = {"provider": "sharadar_direct", "scope": "public_AAPL_sample_only", "tables": {}}
            for table in ("stocks", "fundamentals"):
                content = client.sample(table)
                rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
                validate_header(rows[0] if rows else [], table)
                if len(rows) < 2:
                    raise ProviderError("Public sample contains no rows.")
                (folder / f"{table}.csv").write_bytes(content)
                manifest["tables"][table] = {"rows": len(rows) - 1}
                print(f"{table}: saved {len(rows) - 1} public AAPL sample rows", flush=True)
            write_json(folder / "manifest.json", manifest)
            print(f"Sample only (not a full-universe download): {paths.get_display_uri(folder)}", flush=True)
            return 0
        client = SharadarClient(os.getenv("SHARADAR_API_KEY", ""), settings)
        if args.command == "status":
            for table in settings.tables:
                print(json.dumps({"table": table, "bulk_metadata": client.status(table)}), flush=True)
            return 0
        download_snapshot(paths, settings, client, args.resume, emit=lambda line: print(line, flush=True))
        return 0
    except KeyboardInterrupt:
        print("Interrupted. Resume the printed snapshot ID to skip completed tables.", file=sys.stderr)
        return 130
    except (ProviderError, ValueError, RuntimeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except FileNotFoundError as error:
        if error.filename:
            file=Path(error.filename)
            uri=paths.get_display_uri(file) if 'paths' in locals() else file.resolve().as_uri()
            print(f"Required local file not found: {uri}",file=sys.stderr)
        else:
            print('A required local file was not found; check the selected snapshot and configuration.',file=sys.stderr)
        return 2
    except OSError as error:
        print(f"Filesystem failure ({type(error).__name__}); check permissions and disk space.", file=sys.stderr)
        return 2
    except Exception as error:
        if args.command in {"audit", "normalize", "catalog", "research-check", "backtest", "report", "dashboard"} | COMMANDS:
            print(f"Local processing failed ({type(error).__name__}): {error}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    raise SystemExit(main())

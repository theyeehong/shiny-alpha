"""Offline validation/workflow commands kept separate from provider access."""

from datetime import date
import json
from pathlib import Path

from shiny_alpha.core.settings import ProcessingSettings
from shiny_alpha.portfolio.construction import allocation_names
from shiny_alpha.portfolio.selection import SELECTION_METHODS
from shiny_alpha.strategies.registry import strategy_definition, strategy_names
from shiny_alpha.universe.selection import universe_names


COMMANDS = {"price-returns", "indicator-bench", "data-pipeline", "fred-pipeline", "engine-check", "reconcile", "preflight", "process", "snapshot-diff", "catalog-sql",
            "experiments", "prepare-orders", "reconcile-positions", "frozen-strategy"}


def resources(parser):
    parser.add_argument("--memory-limit", help="Override configs/runtime.toml")
    parser.add_argument("--threads", type=int, help="Override configs/runtime.toml")


def add_system_commands(commands):
    indicators = commands.add_parser("indicator-bench", help="Benchmark batched Bollinger, RSI and volatility on local prices")
    indicators.add_argument("snapshot")
    indicators.add_argument("--start", type=date.fromisoformat, required=True)
    indicators.add_argument("--end", type=date.fromisoformat, required=True)
    indicators.add_argument("--backend", choices=("cpu", "cuda", "both"), default="cpu")
    indicators.add_argument("--benchmark", default="SPY")
    indicators.add_argument("--batch-size", type=int, default=512)
    indicators.add_argument("--bollinger-periods", type=int, nargs="+")
    indicators.add_argument("--rsi-periods", type=int, nargs="+")
    indicators.add_argument("--volatility-periods", type=int, nargs="+")
    resources(indicators)
    returns=commands.add_parser('price-returns',help='Build a capital-independent overnight price calendar for a saved run; no backtest rerun')
    returns.add_argument('snapshot')
    returns.add_argument('--run',default='latest')
    returns.add_argument('--force',action='store_true',help='Rebuild derived sidecars after reviewing changed inputs')
    full = commands.add_parser("data-pipeline", help="Download all configured tables, audit, normalize, catalog, check and preflight in one workflow")
    source = full.add_mutually_exclusive_group()
    source.add_argument("--resume", help="Data-pipeline workflow ID printed before download starts")
    source.add_argument("--snapshot", help="Use an existing complete raw snapshot instead of downloading")
    full.add_argument("--benchmark", help="Benchmark calendar; SPY for a new workflow, retained on resume")
    full.add_argument("--no-publish", action="store_true", default=None)
    full.add_argument("--strict", action="store_true", default=None, help="Block publication and return failure if any validation stage has warnings; retained on resume")
    full.add_argument("--keep-snapshots", action="store_true", default=None, help="Skip cleanup of superseded Sharadar snapshots; retained on resume")
    resources(full)
    fred = commands.add_parser("fred-pipeline", help="Download FRED/ALFRED monthly vintages, validate and normalize locally")
    fred.add_argument("--keep-snapshots", action="store_true", help="Keep superseded FRED/ALFRED snapshots")
    fred.add_argument("--include-credit-spread", action="store_true",
                      help="Include monthly Baa yields for the credit-spread cash overlay")
    commands.add_parser("engine-check", help="Run nine offline, hand-calculated accounting controls")
    replay = commands.add_parser("reconcile", help="Independently replay daily cash/shares from saved ledgers")
    replay.add_argument("snapshot")
    replay.add_argument("--run", default="latest")
    pipeline = commands.add_parser("process", help="Audit -> normalize/reuse -> catalog -> research checks -> publish locally")
    pipeline.add_argument("snapshot")
    pipeline.add_argument("--resume", help="Pipeline run ID printed by a prior process command")
    pipeline.add_argument("--benchmark", default="SPY")
    pipeline.add_argument("--no-publish", action="store_true")
    resources(pipeline)
    preflight = commands.add_parser("preflight", help="Inspect date-scoped missing sessions, stale prices and split-factor candidates")
    preflight.add_argument("snapshot")
    preflight.add_argument("--experiment", type=Path)
    preflight.add_argument("--universe", choices=universe_names(), required=True)
    preflight.add_argument("--strategy", choices=strategy_names(), required=True)
    preflight.add_argument("--allocation", choices=allocation_names(), required=True)
    preflight.add_argument("--selection", choices=SELECTION_METHODS,
                                  help="Pick by strategy rank (default) or lowest-variance subset of the shortlist")
    preflight.add_argument("--start", type=date.fromisoformat)
    preflight.add_argument("--end", type=date.fromisoformat)
    resources(preflight)
    difference = commands.add_parser("snapshot-diff", help="Compare local normalized schemas/counts and optionally exact data rows")
    difference.add_argument("old_snapshot")
    difference.add_argument("new_snapshot")
    difference.add_argument("--table", action="append", default=[], help="Perform an exact row comparison for this table; repeatable")
    resources(difference)
    sql = commands.add_parser("catalog-sql", help="Generate all temporary Parquet views for DBeaver or another SQL editor")
    sql.add_argument("snapshot")
    sql.add_argument("--platform", choices=("native", "windows"), default="native")
    sql.add_argument("--output", type=Path)
    experiments = commands.add_parser("experiments", help="Name, tag, list and compare saved experiments")
    actions = experiments.add_subparsers(dest="experiment_action", required=True)
    listing = actions.add_parser("list")
    listing.add_argument("--snapshot")
    listing.add_argument("--tag")
    listing.add_argument("--status", choices=("complete", "failed", "in_progress"))
    annotation = actions.add_parser("annotate")
    annotation.add_argument("snapshot")
    annotation.add_argument("--run", default="latest")
    annotation.add_argument("--name")
    annotation.add_argument("--tag", action="append")
    annotation.add_argument("--note")
    comparison = actions.add_parser("compare")
    comparison.add_argument("snapshot")
    comparison.add_argument("runs", nargs="+")
    frozen = commands.add_parser("frozen-strategy", help="Freeze a completed strategy, extend it, or draft a rebalance")
    workflow = frozen.add_subparsers(dest="frozen_action", required=True)
    freeze = workflow.add_parser("freeze", help="Save the effective settings of a completed backtest folder")
    freeze.add_argument("name")
    freeze.add_argument("run_folder", help="Paste the printed run URI or the Windows, WSL, or native folder path")
    extend = workflow.add_parser("extend", help="Replay a frozen strategy through a later date on checked data")
    extend.add_argument("name")
    extend.add_argument("snapshot")
    extend.add_argument("--end", type=date.fromisoformat, required=True)
    extend.add_argument("--fred-snapshot", help="Use a specific FRED vintage archive")
    extend.add_argument("--no-pdf", action="store_true")
    plan = workflow.add_parser("plan", help="Rank stocks at a month-end close and optionally size account orders")
    plan.add_argument("name")
    plan.add_argument("snapshot")
    plan.add_argument("--asof", type=date.fromisoformat, required=True, help="Month-end benchmark close")
    plan.add_argument("--fred-snapshot", help="Use a specific FRED vintage archive")
    plan.add_argument("--equity", help="Total USD equity for estimated whole-share targets at the decision close")
    plan.add_argument("--holdings", type=Path, help="CSV date,ticker,quantity for the strategy's account positions")
    plan.add_argument("--quotes", type=Path, help="CSV date,ticker,price with USD reference prices")
    plan.add_argument("--cash", help="Available account cash in USD")
    draft = commands.add_parser("prepare-orders", help="Create offline manual-order drafts from same-date CSV inputs")
    for flag in ("holdings", "targets", "quotes"):
        draft.add_argument("--" + flag, type=Path, required=True)
    draft.add_argument("--cash", required=True, help="Actual available account cash in USD")
    draft.add_argument("--asof", type=date.fromisoformat, required=True)
    draft.add_argument("--experiment", type=Path, default=Path(strategy_definition("momentum").default_experiment))
    positions = commands.add_parser("reconcile-positions", help="Compare user-supplied expected and actual account snapshots")
    positions.add_argument("--expected", type=Path, required=True)
    positions.add_argument("--actual", type=Path, required=True)
    positions.add_argument("--expected-cash", required=True)
    positions.add_argument("--actual-cash", required=True)
    positions.add_argument("--asof", type=date.fromisoformat, required=True)


def handle_system_command(args, paths):
    from shiny_alpha.data.ingestion import new_run_id, write_json
    from shiny_alpha.reporting.analysis import select_backtest
    def saved(file):
        print(f"Saved: {paths.get_display_uri(file)}")
        return file
    if args.command == "indicator-bench":
        from shiny_alpha.data.normalization import latest_normalization
        from shiny_alpha.data.storage.catalog import ResearchCatalog, catalog_path
        from shiny_alpha.research.indicator_benchmark import benchmark_indicators
        from shiny_alpha.signals.indicator_batch import IndicatorPeriods
        changes = {name: tuple(value) for name in ("bollinger", "rsi", "volatility")
                   if (value := getattr(args, name + "_periods")) is not None}
        periods = IndicatorPeriods(**changes)
        _, manifest = latest_normalization(paths, args.snapshot)
        runtime = ProcessingSettings.load(paths)
        memory = args.memory_limit if args.memory_limit is not None else runtime.memory_limit
        threads = args.threads if args.threads is not None else runtime.threads
        with ResearchCatalog(paths, catalog_path(paths, manifest), memory, threads) as catalog:
            report = benchmark_indicators(catalog.connection, args.start, args.end, periods,
                                          backend=args.backend, benchmark=args.benchmark, batch_size=args.batch_size)
        print(json.dumps({"snapshot": args.snapshot, "normalization_id": manifest["normalization_id"], **report}, indent=2))
        return 0
    if args.command=='price-returns':
        from shiny_alpha.reporting.price_returns import ensure_price_calendar
        folder=select_backtest(paths,args.snapshot,args.run)
        result=ensure_price_calendar(paths,folder,force=args.force,emit=print)
        if result is None:
            raise ValueError('Price calendars currently support close-to-open fund strategies.')
        saved(folder/'price_returns.json')
        return 0
    if args.command == "data-pipeline":
        from shiny_alpha.data.full_pipeline import data_pipeline
        file = data_pipeline(paths,resume=args.resume,snapshot=args.snapshot,download_config=args.config,
            memory_limit=args.memory_limit,threads=args.threads,benchmark=args.benchmark,
            publish=False if args.no_publish else None,strict=args.strict,keep_snapshots=args.keep_snapshots)
        return 0 if json.loads(file.read_text())["status"] == "complete" else 1
    if args.command == "fred-pipeline":
        from shiny_alpha.data.fred_pipeline import fred_pipeline
        fred_pipeline(paths, keep_snapshots=args.keep_snapshots, include_credit_spread=args.include_credit_spread)
        return 0
    if args.command == "engine-check":
        from shiny_alpha.research.controls import run_controls
        return 0 if json.loads(run_controls(paths).read_text())["status"] == "passed" else 1
    if args.command == "reconcile":
        from shiny_alpha.research.accounting import reconcile_ledgers
        folder = select_backtest(paths, args.snapshot, args.run)
        manifest = json.loads((folder / "manifest.json").read_text())
        if manifest.get("status") != "complete":
            raise ValueError("Reconcile a completed experiment; incomplete runs contain partial diagnostics.")
        file = saved(reconcile_ledgers(folder, manifest["configuration"]["initial_capital"]))
        report = json.loads(file.read_text())
        print(f"Accounting {report['status']}: {report['sessions_checked']} sessions")
        for error in report["errors"]:
            print(error)
        return 0 if report["status"] == "passed" else 1
    if args.command == "process":
        from shiny_alpha.data.pipeline import process_snapshot
        file = process_snapshot(paths, args.snapshot, resume=args.resume, benchmark=args.benchmark,
                                memory_limit=args.memory_limit, threads=args.threads, publish=not args.no_publish)
        return 0 if json.loads(file.read_text())["status"] == "complete" else 1
    if args.command == "catalog-sql":
        from shiny_alpha.data.sql_export import export_catalog_sql
        saved(export_catalog_sql(paths, args.snapshot, target_platform=args.platform, output=args.output))
        return 0
    if args.command == "snapshot-diff":
        from shiny_alpha.data.snapshots import snapshot_difference
        report = snapshot_difference(paths, args.old_snapshot, args.new_snapshot, tables=args.table,
                                     memory_limit=args.memory_limit, threads=args.threads)
        file = paths.data / "experiments/snapshot_diffs" / new_run_id() / "snapshot_difference.json"
        file.parent.mkdir(parents=True)
        write_json(file, report)
        saved(file)
        print(json.dumps(report, indent=2))
        return 0
    if args.command == "preflight":
        from shiny_alpha.backtest.config import BacktestConfig
        from shiny_alpha.backtest.market import CatalogMarket
        from shiny_alpha.data.normalization import latest_normalization
        from shiny_alpha.data.storage.catalog import ResearchCatalog, catalog_path
        from shiny_alpha.research.preflight import inspect_market
        experiment = args.experiment or Path(strategy_definition(args.strategy).default_experiment)
        changes = {name: getattr(args, name) for name in ("universe", "strategy", "allocation", "selection")
                       if getattr(args, name) is not None}
        changes.update({name: getattr(args, name) for name in ("start", "end", "memory_limit", "threads") if getattr(args, name) is not None})
        config = BacktestConfig.load(paths.code / experiment, ProcessingSettings.load(paths),
                                     overrides=changes, macro_dir=paths.code / "configs/macro")
        manifest_path, manifest = latest_normalization(paths, args.snapshot)
        with ResearchCatalog(paths, catalog_path(paths, manifest), config.memory_limit, config.threads) as catalog:
            if strategy_definition(config.strategy).execution_model=='close_to_open':
                from shiny_alpha.backtest.fund_market import FundMarket
                from shiny_alpha.research.fund_readiness import inspect_funds
                report=inspect_funds(FundMarket(catalog,config))
            else:
                from shiny_alpha.execution.otc_notices import load_otc_notices
                notice_path = paths.code / "configs/data/otc_notices.toml"
                notices = load_otc_notices(notice_path) if manifest.get("provider") == "sharadar_direct" else None
                report = inspect_market(CatalogMarket(catalog, config), otc_notices=notices)
        from shiny_alpha.data.ingestion import checksum
        report.update(snapshot=args.snapshot, normalization=manifest["normalization_id"],
                      normalized_manifest_sha256=checksum(manifest_path), configuration=config.to_dict())
        file = paths.data / "experiments/preflights" / args.snapshot / new_run_id() / "preflight.json"
        file.parent.mkdir(parents=True)
        write_json(file, report)
        saved(file)
        for warning in report["warnings"]:
            print(warning)
        return 0
    if args.command == "experiments":
        from shiny_alpha.research.experiments import annotate_run, compare_runs, list_experiments
        if args.experiment_action == "list":
            print(json.dumps(list_experiments(paths, snapshot=args.snapshot, tag=args.tag, status=args.status), indent=2))
        elif args.experiment_action == "annotate":
            folder = select_backtest(paths, args.snapshot, args.run)
            saved(annotate_run(folder, name=args.name, tags=args.tag, notes=args.note))
        else:
            print(json.dumps(compare_runs([select_backtest(paths, args.snapshot, run) for run in args.runs]), indent=2))
        return 0
    if args.command == "prepare-orders":
        from shiny_alpha.execution.manual import prepare_orders
        from shiny_alpha.backtest.config import BacktestConfig
        config = BacktestConfig.load(paths.code / args.experiment, ProcessingSettings.load(paths))
        saved(prepare_orders(paths, holdings_file=args.holdings, targets_file=args.targets, quotes_file=args.quotes,
                             cash=args.cash, asof=args.asof, config=config))
        return 0
    if args.command == "frozen-strategy":
        from shiny_alpha.execution.frozen import extend_strategy, freeze_strategy, plan_strategy
        if args.frozen_action == "freeze":
            saved(freeze_strategy(paths, args.name, args.run_folder))
        elif args.frozen_action == "extend":
            if not args.no_pdf:
                from shiny_alpha.reporting.pdf import ensure_pdf_support
                ensure_pdf_support()
            file = extend_strategy(paths, args.name, args.snapshot, args.end, fred_snapshot=args.fred_snapshot,
                                   generate_pdf=False, emit=lambda _: None)
            print(paths.get_display_uri(file.parent))
            result = json.loads(file.read_text(encoding="utf-8"))
            if result["status"] != "complete":
                print(f"Backtest stopped: {result.get('error', 'See the saved diagnostics.')}")
                return 1
            if not args.no_pdf:
                from shiny_alpha.reporting.pdf import create_backtest_pdfs
                create_backtest_pdfs(paths, args.snapshot, file.parent.name, emit=lambda _: None)
        else:
            file = plan_strategy(paths, args.name, args.snapshot, args.asof, fred_snapshot=args.fred_snapshot,
                                 holdings=args.holdings, quotes=args.quotes, cash=args.cash, equity=args.equity)
            print((file.parent / "plan.md").read_text(encoding="utf-8"), end="")
            print(paths.get_display_uri(file.parent))
        return 0
    if args.command == "reconcile-positions":
        from shiny_alpha.execution.manual import reconcile_positions
        file = saved(reconcile_positions(paths, expected_file=args.expected, actual_file=args.actual,
                      expected_cash=args.expected_cash, actual_cash=args.actual_cash, asof=args.asof))
        report = json.loads(file.read_text())
        print(json.dumps(report, indent=2))
        return 0 if report["status"] == "matched" else 1
    raise ValueError("Unsupported system command.")

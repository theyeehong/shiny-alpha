"""Run strategies with independent compound and fixed-notional portfolios."""
from dataclasses import replace
import json
from shiny_alpha.data.ingestion import write_json
from shiny_alpha.strategies.registry import strategy_definition


def _run_modes(paths, snapshot, config, modes, emit, options, reuse=None):
    from shiny_alpha.backtest.run import run_backtest

    strategy = strategy_definition(config.strategy)
    overnight = strategy.execution_model == "close_to_open"
    files={}
    for mode in modes:
        changes = {}
        if mode == "fixed_notional":
            changes.update(initial_capital=config.daily_budget if overnight else config.entry_budget,
                           cash_reserve=0)
            if not overnight:
                changes["allocation"] = "equal_weight"
        variant = replace(config, sizing_mode=mode, **changes)
        lookback = ""
        if strategy.lookback_mode:
            lookback = f" ({', '.join(map(str, variant.momentum_lookbacks))} months)"
        label = f"{variant.strategy}{lookback} with {mode} sizing"
        file = reuse.take(variant, label, emit) if reuse is not None else None
        if file is None:
            emit(f"Running {label}")
            file = run_backtest(paths, snapshot, variant, emit=emit, generate_pdf=False, **options)
        files[mode]=file
        saved = json.loads(file.read_text())
        if saved["status"] != "complete":
            return files, file
        if variant.uses_fred:
            options["fred_snapshot"] = saved["fred_snapshot"]
            if reuse is not None:
                reuse.fred_snapshot = saved["fred_snapshot"]
    if len(files)==2:
        from shiny_alpha.reporting.analysis import load_backtest_report
        reports={mode:load_backtest_report(file.parent) for mode,file in files.items()}
        link={'schema_version':1,'snapshot':snapshot,'runs':{mode:file.parent.name for mode,file in files.items()},
            'input_sha256':{report.folder.name:report.hashes for report in reports.values()}}
        for file in files.values():write_json(file.parent/'sizing_comparison.json',link)
        emit('Both sizing methods completed; linked dashboard and PDF comparisons are ready.')
    return files, None


def run_sizing_backtests(paths, snapshot, config, emit=print, *, sizing="both",
                         generate_pdf=True, resume=False, **options):
    if sizing not in {"both", "compound", "fixed_notional"}:
        raise ValueError("Unknown sizing comparison mode.")
    if config.allocation == "minimum_variance" and sizing != "compound":
        raise ValueError("Minimum variance requires --sizing compound.")
    if config.cash_policy != "off" and sizing != "compound":
        raise ValueError("Cash policies require --sizing compound.")
    if generate_pdf:
        from shiny_alpha.reporting.pdf import ensure_pdf_support
        ensure_pdf_support()
    modes = ("compound", "fixed_notional") if sizing == "both" else (sizing,)
    strategy = strategy_definition(config.strategy)
    variants = (config,)
    if strategy.lookback_mode == "sweep":
        variants = tuple(replace(config, lookback_months=months) for months in config.momentum_lookbacks)
    reuse = None
    if resume:
        if strategy.execution_model != "next_open" or not strategy.supports_sizing:
            raise ValueError("Resume requires an equity strategy with selectable sizing.")
        from shiny_alpha.backtest.reuse import SavedPortfolios
        reuse = SavedPortfolios(paths, snapshot, **options)
    runs = {}
    for variant in variants:
        runs[variant.lookback_months], failed = _run_modes(paths, snapshot, variant, modes, emit, options, reuse)
        if failed is not None:
            return failed
    if len(runs) > 1:
        from shiny_alpha.reporting.momentum import link_momentum_runs
        link_momentum_runs(snapshot, runs)
    primary = next(iter(runs.values()))[modes[0]]
    if generate_pdf:
        from shiny_alpha.reporting.pdf import create_backtest_pdfs
        create_backtest_pdfs(paths, snapshot, primary.parent.name, emit=emit)
    return primary

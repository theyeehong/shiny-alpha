"""Reproducible local runner, provenance checks and artifact publication."""

from dataclasses import asdict, replace
import json
from pathlib import Path

from shiny_alpha.backtest.engine import next_monthly_rebalance, simulate
from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.core.locking import exclusive_lock
from shiny_alpha.core.observability import runtime_provenance, RunProfiler, failure_diagnostic
from shiny_alpha.core.settings import configuration_warnings
from shiny_alpha.data.ingestion import checksum, new_run_id, utc_now, write_json
from shiny_alpha.data.normalization import latest_normalization
from shiny_alpha.data.providers.contracts import dividend_basis_for_provider
from shiny_alpha.data.storage.catalog import ResearchCatalog, catalog_path
from shiny_alpha.data.validation import snapshot_folder
from shiny_alpha.execution.corporate_actions import load_outcome_overrides
from shiny_alpha.execution.fees.moomoo_malaysia import MoomooMalaysiaFees
from shiny_alpha.execution.fees.base import FeeQuote
from shiny_alpha.execution.otc_notices import load_otc_notices
from shiny_alpha.portfolio.construction import configured_constructor
from shiny_alpha.reporting.backtest import ResultWriter, summary_markdown
from shiny_alpha.research.metrics import performance
from shiny_alpha.research.readiness import check_files
from shiny_alpha.research.accounting import reconcile_ledgers, AccountingError
from shiny_alpha.research.preflight import inspect_market
from shiny_alpha.strategies.registry import strategy_definition
from shiny_alpha.universe.selection import universe_definition, UniverseFilteredSignal


ASSUMPTIONS = [
    "Research baseline, not a claim of profitability or an execution-ready strategy.",
    "Signals and sizing use information through the decision close; fixed share targets execute next session at imputed raw open plus slippage.",
    "No current isdelisted, current market capitalization, current exchange or current index-membership filter.",
    "Instrument categories are supplied snapshot classifications; historical category changes are not reconstructed.",
    "Whole-share buys; corporate-action-created fractions may remain and be sold, assuming broker eligibility.",
    "Cash-funded, long-only. Orders exceeding available cash at their actual simulated fill are rejected, not resized using future prices.",
    "Cash dividends are credited at ex-date CLOSE with configured withholding; actual payment dates are not supplied or modelled.",
    "Adjusted closes are used for signals only. Portfolio marks use raw closes; dividend cash is not counted twice.",
    "Split ratios are validated against source price-factor rounding intervals using source_price_tick, with the existing residual allowance of 0.3% relative or 0.003 absolute ratio units. Only source split actions or versioned, evidence-backed missing-split reviews change shares; unexplained factors, unresolved held events and missing marks stop the run.",
    "ADR-ratio events describe underlying sharefactor metadata and do not alone multiply traded listing units. Any actual listing-unit split still requires a separate validated source or reviewed split action.",
    "Exact native USD acquisition cash and common/preferred/warrant security legs use documented historical listing units. Foreign-currency, estimated, election and unmapped/unpriced receiving-security outcomes still require explicit handling.",
    "Versioned complete settlement reviews pin source legs and a sourced final holder route; conflicting/changed packages stop. Filed effective dates can explicitly override the generic warehouse last-trade timing convention.",
    "SPAC merger/unit-separation rows describe the current common listing, not a quantified prior-unit conversion. Verified equity cancellation writes off the original shares at the legal date; earlier missing-price gaps and unresolved outcomes still stop.",
    "Exact foreign acquisition cash can use a dated local USD-per-foreign-unit FX research reference, available on/before the warehouse source date and at most seven days old. Actual depositary conversion, delivery/payment delays and conversion fees are not reconstructed.",
    "Provider acquisition/delisting dates are last-trade dates; supported consideration is processed before the following benchmark session's open. Actual settlement/payment lags are not supplied or modelled.",
    "acquisitionby/acquisitionof are relationship markers; their market-cap values do not create cash flows or define per-share consideration.",
    "An acquisitionof marker does not terminate the acquiring company's position. Acquisition elections and ambiguous linked reorganizations still need explicit handling.",
    "Paired spinoff ratios distribute raw receiving shares to pre-event holders before the session opens. Parent shares remain. Fractional receiving shares are retained and marked at actual raw closes. The source valuation is checked in raw and split-adjusted parent units.",
    "Spinoff valuations are reconciled with parent price adjustments separately from cash dividends. Actual share-delivery lags, in-kind distribution taxes and cash-in-lieu are not modelled. Missing receiving marks or ambiguous same-session economic events stop the run.",
    "Stock receipts are added to frozen targets to preserve existing planned order deltas; newly received shares remain until a later decision can target their sale.",
    "Acquisition consideration is interpreted as effective-date cash and raw receiving shares per raw source share.",
    "Adjusted-price checks propagate half of the configured source_price_tick (default USD 0.001) through source price ratios; this assumes rounding to the nearest increment. Unexplained changes outside that interval plus 2 cents per raw share stop the run.",
    "Dividend auto mode uses declared provider units when available (Sharadar: split-adjusted), and validates them against the source-rounding interval plus 2 cents per raw share or 5% of the implied cash distribution. Unknown-source ambiguous units stop the run. Explicit configured bases take precedence.",
    "The benchmark uses gross adjusted-price total return from the first simulated open, without strategy fees or withholding.",
    "Benchmark observations define sessions; this does not independently validate every historical exchange holiday or trading halt.",
    "The fee schedule is a constant current-cost scenario, with configured FX/SST assumptions; historical broker rates are not reconstructed.",
    "Sale proceeds are available for same-session buys; settlement restrictions, cash interest, reorganization charges and cash-in-lieu mechanics are not modelled.",
    "The final portfolio is marked to market, not force-liquidated. Ending liquidation fees are not included.",
]


def matching_research_check(paths, run_id, manifest_path, normalized):
    candidates = []
    folder = paths.data / "experiments/research_checks" / run_id
    for path in folder.glob("*/research_check.json"):
        report = json.loads(path.read_text(encoding="utf-8"))
        if report.get("normalization_id") == normalized["normalization_id"]:
            candidates.append((report.get("created_at", ""), path, report))
    if not candidates:
        raise ValueError(f"Run shiny-alpha research-check {run_id} --verify-hashes before backtesting.")
    _, path, report = max(candidates, key=lambda item: item[0])
    if report.get("status") != "passed" or report.get("normalized_manifest_sha256") != checksum(manifest_path):
        raise ValueError("Latest matching research check failed or belongs to changed inputs; resolve it first.")
    return path, report


def required_macro_series(config):
    from shiny_alpha.data.fred_pipeline import CREDIT_SPREAD_SERIES, YIELD_CURVE_SERIES

    required = set(YIELD_CURVE_SERIES) if config.cash_policy != "off" else set()
    if config.cash_policy == "yield_curve_credit":
        required.update(CREDIT_SPREAD_SERIES)
    return required


def backtest_tables(config):
    specification = strategy_definition(config.strategy)
    needed = {"funds", "tickers", "actions"}
    if specification.execution_model != "close_to_open":
        needed.add("stocks")
    return needed | specification.required_tables | universe_definition(config.universe).required_tables


def build_signal(market, config, macro_source):
    specification = strategy_definition(config.strategy)
    if config.indicator_backend == "cpu":
        strategy_signal = specification.factory(config)
    elif specification.lookback_mode == "composite":
        strategy_signal = specification.factory(config, market)
    elif specification.lookback_mode == "sweep":
        from shiny_alpha.signals.batched_momentum import BatchedMomentumSignal
        strategy_signal = BatchedMomentumSignal(config, market)
    else:
        from shiny_alpha.signals.batched_indicators import BatchedIndicatorSignal
        strategy_signal = BatchedIndicatorSignal(config, market)
    macro_filter = None
    if config.macro_regime != "off":
        from shiny_alpha.research.macro_regime import MacroRegime
        from shiny_alpha.universe.macro_filter import MacroSectorFilter
        macro_filter = MacroSectorFilter(market, MacroRegime(market.connection, macro_source, config))
    signal = UniverseFilteredSignal(strategy_signal, universe_definition(config.universe).factory(market), macro_filter)
    return strategy_signal, signal


def build_cash_policy(market, config, macro_source):
    if config.cash_policy == "off":
        return None
    from shiny_alpha.research.yield_curve import YieldCurveCashPolicy
    curve = YieldCurveCashPolicy(market, macro_source, config)
    if config.cash_policy == "yield_curve_credit":
        from shiny_alpha.research.credit_spread import CreditSpreadCashPolicy
        return CreditSpreadCashPolicy(curve, market.connection, macro_source, config)
    return curve


def run_backtest(paths, run_id, config, emit=print, *, generate_pdf=True, cost_scenario="standard",
                 run_metadata=None, command_line=None, fred_snapshot=None, frozen_strategy=None):
    strategy_spec = strategy_definition(config.strategy)
    if strategy_spec.lookback_mode == "sweep" and isinstance(config.lookback_months, tuple):
        raise ValueError("Use run_sizing_backtests for a momentum lookback_months array.")
    if cost_scenario not in {"standard", "no_trading_costs"}:
        raise ValueError("Cost scenario must be standard or no_trading_costs.")
    requested_slippage = config.slippage_bps
    if cost_scenario == "no_trading_costs":
        config = replace(config, slippage_bps=0)
    universe_spec = universe_definition(config.universe)
    if generate_pdf:
        from shiny_alpha.reporting.pdf import ensure_pdf_support
        ensure_pdf_support()
    snapshot_folder(paths, run_id)
    # Reserve the run directory under the same lock retention uses to check
    # references. It pins the inputs for this and future reproductions.
    with exclusive_lock(paths.data / "cache/locks" / f"retain-{run_id}.lock"):
        normalized_path, normalized = latest_normalization(paths, run_id)
        source_dividend_basis = dividend_basis_for_provider(normalized.get("provider"))
        output = paths.data / "experiments/backtests" / run_id / new_run_id()
        output.mkdir(parents=True)
    manifest_path = output / "manifest.json"
    assumptions=list(ASSUMPTIONS)
    if config.macro_regime != "off":
        from shiny_alpha.universe.macro_filter import ASSUMPTIONS as MACRO_ASSUMPTIONS
        assumptions.extend(MACRO_ASSUMPTIONS)
    if config.cash_policy != "off":
        from shiny_alpha.research.yield_curve import ASSUMPTIONS as CASH_ASSUMPTIONS
        assumptions.extend(CASH_ASSUMPTIONS)
    if config.cash_policy == "yield_curve_credit":
        from shiny_alpha.research.credit_spread import ASSUMPTIONS as CREDIT_ASSUMPTIONS
        assumptions.extend(CREDIT_ASSUMPTIONS)
    if strategy_spec.execution_model != "close_to_open" and normalized.get("provider") == "sharadar_direct":
        assumptions.append("Reviewed OTC moves, listed-unit retirements, mergers with shareholder elections and selected spinoffs block opening buys from the next exchange session after the announcement in Eastern time. Held shares are offered for sale at the first usable exchange open, with ordinary sell fees and slippage. Temporary spinoff restrictions specify an exit deadline and a date when trading eligibility resumes.")
    if strategy_spec.execution_model=='close_to_open':
        replacements={'Signals and sizing':'Entries execute at the regular close, exits at the next regular open; closing whole-share sizing is explicitly idealized and includes fees/slippage.',
            'Cash-funded, long-only.':'Cash-funded, long-only. Idealized closing targets maximize affordable whole shares within allocation budgets, including modeled fees and slippage.',
            'Adjusted closes are used':'Raw prices drive fills and marks; fully adjusted prices validate actions and measure the benchmark. Cash dividends are not counted twice.'}
        assumptions=[next((value for prefix,value in replacements.items() if line.startswith(prefix)),line) for line in assumptions]
        assumptions=[line for line in assumptions if not line.startswith(('The benchmark uses gross','The final portfolio is marked'))]
        assumptions.extend(['The benchmark starts at the first simulated close, with gross adjusted-close total return and no strategy fees/withholding.',
            'No closing buy is made on the last session. Ending positions are flat after the final opening sale and its fees.',
            'Ex-date dividends belong to overnight holders entering that session; credited at close after that day\'s buys. Actual payment lags are not modeled.'])
    if config.sizing_mode=='fixed_notional':
        assumptions=[line for line in assumptions if not line.startswith('Cash-funded, long-only.')]
        if strategy_spec.execution_model == "close_to_open":
            assumptions.append('Fixed-notional mode restores trading cash to daily_budget before every eligible close. Whole shares include entry costs; residual cash is retained until the next reset. Profits are withdrawn, losses topped up, and mandatory exit fees can receive an explicit top-up.')
        else:
            assumptions.append("Each new long position has the same fee-inclusive entry_budget. Whole-share targets use the prior close and remain fixed. Opening buys that exceed the budget after slippage and fees are rejected. The opening cash balance is reset to the sum of pending entry budgets when there are new buy targets. Residual cash and sale proceeds are held until a later reset. Existing positions keep their ordinary exits and are marked through the end of the run.")
            if strategy_spec.fixed_notional_rebalance:
                assumptions.append("Positions that remain selected keep their existing shares. Names that leave the selection target a full exit at the next open.")
        assumptions.append("External funding is unlimited in this research scenario. Funding transfers are excluded from trading P&L. Reports show net USD P&L and dollar drawdown.")
    if config.selection == "low_variance":
        assumptions.append(
            f"Test combinations of up to {config.holdings} names within the top {config.selection_pool_size} "
            f"eligible signal ranks using {config.covariance_sessions} aligned returns through the decision close. "
            f"Rank combinations by equal-weight variance with {config.covariance_shrinkage:.0%} shrinkage toward "
            "the sample variances on the diagonal. If too few names have complete history, use the original signal ranks."
        )
    if config.allocation == "minimum_variance":
        assumptions.append(
            f"Minimum variance uses {config.covariance_sessions} aligned trailing daily returns through the decision "
            f"close and shrinks sample covariance {config.covariance_shrinkage:.0%} toward a scaled identity matrix. "
            "Incomplete or flat return history uses equal weights on the same picks."
        )
    manifest = {"schema_version": 1, "status": "in_progress", "source_run_id": run_id,
                'execution_model':strategy_spec.execution_model,
                "normalization_id": normalized["normalization_id"],
                "normalized_manifest_sha256": checksum(normalized_path), "created_at": utc_now(),
                "configuration": config.to_dict(),
                "cost_scenario": cost_scenario,
                "requested_slippage_bps": requested_slippage,
                "configuration_warnings": configuration_warnings(config),
                "dividend_unit_policy": {"requested": config.dividend_basis,
                    "provider": normalized.get("provider"), "provider_basis": source_dividend_basis,
                    "effective": (source_dividend_basis or "statistical_auto") if config.dividend_basis == "auto" else config.dividend_basis},
                "assumptions": [*assumptions, *[line for line in strategy_spec.assumptions if config.sizing_mode!='fixed_notional' or 'No settlement restrictions, cash interest, or external deposits' not in line], *universe_spec.assumptions]}
    if command_line:
        manifest["command_line"] = command_line
    if frozen_strategy is not None:
        manifest["frozen_strategy"] = frozen_strategy
    write_json(manifest_path, manifest)
    profiler = RunProfiler()
    preview = None
    writer, metrics = None, None
    try:
        macro_source = None
        if config.uses_fred:
            from shiny_alpha.data.macro_snapshot import resolve_macro_snapshot
            with profiler.stage("macro_inputs"):
                with exclusive_lock(paths.data / "cache/locks/fred-pipeline.lock"):
                    macro_source = resolve_macro_snapshot(paths, fred_snapshot, required_series=required_macro_series(config))
                    manifest["fred_snapshot"] = macro_source.snapshot
                    manifest["macro_inputs"] = macro_source.provenance(paths)
                    write_json(manifest_path, manifest)
        elif fred_snapshot is not None:
            raise ValueError("A FRED snapshot requires an enabled macro regime or yield-curve cash policy.")
        if run_metadata:
            from shiny_alpha.research.experiments import annotate_run
            annotate_run(output, **run_metadata)
        manifest["runtime"] = runtime_provenance(paths)
        for warning in manifest["configuration_warnings"]:
            emit(f"Configuration: {warning}")
        report_path, report = matching_research_check(paths, run_id, normalized_path, normalized)
        manifest.update(research_check=report_path.relative_to(paths.root).as_posix(),
                        research_check_sha256=checksum(report_path), research_warnings=report.get("warnings", []))
        needed = backtest_tables(config)
        if not needed <= set(normalized["tables"]):
            raise ValueError(f"Selected strategy/universe is missing normalized tables: {', '.join(sorted(needed - set(normalized['tables'])))}.")
        manifest["input_tables"] = sorted(needed)
        emit(f"Verifying {len(needed)} input datasets for strategy={config.strategy}, universe={config.universe}, allocation={config.allocation}")
        with profiler.stage("input_integrity"):
            manifest["input_integrity"] = check_files(normalized_path.parent,
                {"tables": {name: normalized["tables"][name] for name in needed}}, config.verify_input_hashes)
        fee_path = (paths.code / config.fee_config).expanduser().resolve()
        fees, fee_assumptions = MoomooMalaysiaFees.load(fee_path)
        manifest.update(fee_parameters=asdict(fees), fee_profile_sha256=checksum(fee_path),
                        fee_assumptions=fee_assumptions)
        if cost_scenario == "no_trading_costs":
            manifest["configured_fee_parameters"] = dict(manifest["fee_parameters"])
            manifest["fee_parameters"] = {key: value if key == "usd_myr" else 0
                                           for key, value in manifest["fee_parameters"].items()}
            class NoTradingFees:
                def quote(self, side, quantity, price):
                    return FeeQuote({})
            fees = NoTradingFees()
            manifest["assumptions"].insert(0, "Diagnostic no_trading_costs scenario: commissions and other trading fees plus slippage are zero; dividend withholding and every other setting remain active. This is a separate simulated path, not fees added back to a costed curve.")
        override_path = (paths.code / config.outcome_overrides).expanduser().resolve() if config.outcome_overrides else None
        overrides = load_outcome_overrides(override_path)
        if override_path:
            manifest["outcome_overrides_sha256"] = checksum(override_path)
        write_json(manifest_path, manifest)
        writer = ResultWriter(output)
        simulation_inputs = {"source_dividend_basis": source_dividend_basis}
        with ResearchCatalog(paths, catalog_path(paths, normalized), config.memory_limit, config.threads) as catalog:
            with profiler.stage("market_setup"):
                if strategy_spec.execution_model=='close_to_open':
                    from shiny_alpha.backtest.fund_market import FundMarket
                    market=FundMarket(catalog,config)
                else:
                    market = CatalogMarket(catalog, config)
                    if normalized.get("provider") == "sharadar_direct":
                        notice_path = paths.code / "configs/data/otc_notices.toml"
                        notice_hash = checksum(notice_path) if notice_path.is_file() else None
                        notices = load_otc_notices(notice_path)
                        simulation_inputs["otc_notices"] = notices
                        manifest["otc_notices"] = {
                            "file": notice_path.relative_to(paths.root).as_posix(),
                            "sha256": notice_hash,
                            "records": [item.provenance() for item in notices.values()],
                        }
                review_path = market.action_review_path
                manifest["action_reviews"] = {
                    "file": review_path.relative_to(paths.root).as_posix() if review_path and review_path.is_file() else None,
                    "sha256": checksum(review_path) if review_path and review_path.is_file() else None,
                    "events": [{"security_id": item.security_id, "date": item.date.isoformat(), "ratio": item.ratio,
                                "reason": item.reason, "evidence": list(item.evidence)} for item in market.action_reviews],
                    "aliases": [asdict(item) for item in getattr(market, "action_aliases", ())],
                }
                close_reviews = getattr(market, "adjusted_close_reviews", ())
                if close_reviews:
                    manifest["action_reviews"]["adjusted_close_corrections"] = [
                        {**asdict(item), "date": item.date.isoformat()} for item in close_reviews
                    ]
                    manifest["assumptions"].append(
                        "Reviewed adjusted-close corrections are recorded in the manifest and applied to the stock price view. Raw closes drive fills and portfolio marks."
                    )
                manifest['settlement_reviews']={
                    'sha256':checksum(market.settlement_review_path) if market.settlement_review_path and market.settlement_review_path.is_file() else None,
                    'events':json.loads(json.dumps([asdict(item) for item in market.settlement_reviews],default=str))}
                manifest['fx_reference']={'sha256':checksum(market.fx_path) if market.fx_path and market.fx_path.is_file() else None,
                    'rates':len(market.fx.rates),'policy':'USD per foreign unit, latest reference on/before source date, at most seven calendar days old; research conversion scenario.'}
            with profiler.stage("data_preflight"):
                if strategy_spec.execution_model=='close_to_open':
                    from shiny_alpha.research.fund_readiness import inspect_funds
                    preflight=inspect_funds(market)
                else:
                    preflight = inspect_market(market, otc_notices=simulation_inputs.get("otc_notices"))
                write_json(output / "preflight.json", preflight)
                manifest["preflight"] = {"status": preflight["status"], "warnings": preflight["warnings"], "file": "preflight.json"}
                emit(f"Data preflight: {len(preflight['warnings'])} coverage warnings; see preflight.json")
            with profiler.stage("indicator_prepare"):
                strategy_signal, signal = build_signal(market, config, macro_source)
            if config.indicator_backend != "cpu":
                manifest["indicator_compute"] = {
                    "backend": config.indicator_backend,
                    "device": strategy_signal.device,
                    "simulated": strategy_signal.simulated,
                }
            if config.cash_policy != "off":
                simulation_inputs["cash_policy"] = build_cash_policy(market, config, macro_source)
            with profiler.stage("simulation"):
                if strategy_spec.execution_model == "close_to_open":
                    from shiny_alpha.backtest.overnight import simulate_overnight
                    simulate_overnight(market, config, signal, configured_constructor(config),
                                       fees, overrides, writer.emit, progress=emit, **simulation_inputs)
                else:
                    def emit_row(table, row):
                        with profiler.simulation_step("ledger_writes"):
                            writer.emit(table, row)

                    allocator = configured_constructor(config)
                    with market.batch_action_reads():
                        portfolio = simulate(market, config, signal, allocator, fees, overrides, emit_row,
                                             progress=emit, measure=profiler.simulation_step, **simulation_inputs)
            if strategy_spec.execution_model == "next_open" and config.rebalance == "monthly":
                with profiler.stage("next_rebalance_preview"):
                    last = writer.equity[-1]
                    preview = next_monthly_rebalance(last["date"], portfolio, last["equity"], market,
                                                     signal, allocator, config, fees=fees,
                                                     otc_notices=simulation_inputs.get("otc_notices"),
                                                     cash_policy=simulation_inputs.get("cash_policy"))
        writer.close()
        if len(writer.equity) != len(market.dates):
            raise AccountingError("Saved equity sessions differ from the simulation calendar.")
        with profiler.stage("accounting_replay"):
            write_json(manifest_path, manifest)
            audit_path = reconcile_ledgers(output, config.initial_capital)
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            manifest["accounting"] = {"status": audit["status"], "sessions_checked": audit["sessions_checked"],
                                      "report": audit_path.relative_to(output).as_posix()}
            if audit["status"] != "passed":
                raise AccountingError("; ".join(audit["errors"]))
        if checksum(normalized_path) != manifest["normalized_manifest_sha256"]:
            raise ValueError("Normalized manifest changed during the backtest.")
        if macro_source is not None:
            macro_source.verify()
        if manifest.get("action_reviews", {}).get("sha256") and checksum(review_path) != manifest["action_reviews"]["sha256"]:
            raise ValueError("Action-review policy changed during the backtest.")
        for key,path in (('settlement_reviews',market.settlement_review_path),('fx_reference',market.fx_path)):
            current_hash=checksum(path) if path and path.is_file() else None
            if current_hash!=manifest[key]['sha256']:
                raise ValueError(f'{key} changed during the backtest.')
        if "otc_notices" in manifest:
            current_hash = checksum(notice_path) if notice_path.is_file() else None
            if current_hash != manifest["otc_notices"]["sha256"]:
                raise ValueError("Exchange exit notices changed during the backtest.")
        if runtime_provenance(paths)["code_sha256"] != manifest["runtime"]["code_sha256"]:
            raise ValueError("Source code changed during the backtest; start a new run with a stable code version.")
        if config.sizing_mode=='fixed_notional':
            from shiny_alpha.research.fixed_notional import fixed_performance
            per_position = strategy_spec.execution_model == "next_open"
            budget = config.entry_budget if per_position else config.daily_budget
            metrics = fixed_performance(writer.equity, config.initial_capital, budget, writer.funding,
                                        per_position=per_position)
        else:
            metrics = performance(writer.equity, config.initial_capital)
        metrics["trading"] = {name: float(value) if not isinstance(value, int) else value for name, value in writer.totals.items()}
        write_json(output / "metrics.json", metrics)
        manifest.update(status="complete", completed_at=utc_now(), metrics=metrics)
        if preview is not None:
            manifest["next_rebalance"] = preview
        if writer.credit_coverage:
            manifest["credit_spread_coverage"] = dict(writer.credit_coverage)
    except (Exception, KeyboardInterrupt) as error:
        manifest.update(status="failed", stopped_at=utc_now(), error=f"{type(error).__name__}: {error}")
        manifest["failure"] = failure_diagnostic(error, profiler.current_stage)
        write_json(output / "diagnostic.json", manifest["failure"])
        emit(f"Backtest stopped: {manifest['error']}")
    finally:
        if writer is not None:
            writer.close()
        manifest["profile"] = profiler.finish()
        write_json(output / "profile.json", manifest["profile"])
    write_json(manifest_path, manifest)
    summary_markdown(output / "report.md", manifest, metrics if manifest["status"] == "complete" else None)
    emit(f"Backtest {manifest['status']}: {paths.get_display_uri(manifest_path)}")
    emit(f"Readable report: {paths.get_display_uri(output / 'report.md')}")
    if manifest['status']=='complete' and strategy_spec.execution_model=='close_to_open':
        from shiny_alpha.reporting.price_returns import ensure_price_calendar
        try:
            ensure_price_calendar(paths,output,emit=emit)
        except Exception as error:
            raise RuntimeError(f'Backtest saved as complete, but the price-return calendar failed: {error}. Retry without rerunning trades: shiny-alpha price-returns {run_id} --run {output.name}') from error
    if manifest["status"] == "complete" and generate_pdf:
        from shiny_alpha.reporting.pdf import create_backtest_pdfs
        emit("Creating PDF reports from the completed backtest")
        try:
            # Ledgers are closed and the manifest is final before hashing them.
            # Pin this exact experiment even if another run completes in parallel.
            create_backtest_pdfs(paths, run_id, run=output.name, emit=emit)
        except Exception as error:
            raise RuntimeError(
                f"Backtest saved as complete, but PDF generation failed ({type(error).__name__}: {error}). "
                f"Retry the PDF without rerunning the backtest: shiny-alpha report {run_id} --run {output.name}"
            ) from error
    return manifest_path

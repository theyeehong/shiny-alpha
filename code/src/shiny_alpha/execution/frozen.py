"""Freeze effective versions, extend research, and generate reviewable monthly plans."""

import csv
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import next_monthly_rebalance
from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.backtest.models import Portfolio
from shiny_alpha.backtest.run import (backtest_tables, build_cash_policy, build_signal,
                                     matching_research_check, required_macro_series, run_backtest)
from shiny_alpha.core.locking import exclusive_lock
from shiny_alpha.core.observability import runtime_provenance
from shiny_alpha.data.ingestion import checksum, utc_now, write_json
from shiny_alpha.data.macro_snapshot import resolve_macro_snapshot
from shiny_alpha.data.normalization import latest_normalization
from shiny_alpha.data.storage.catalog import ResearchCatalog, catalog_path
from shiny_alpha.execution.fees.moomoo_malaysia import MoomooMalaysiaFees
from shiny_alpha.execution.manual import DRAFT_COLUMNS, draft_orders, snapshot_rows
from shiny_alpha.execution.otc_notices import load_otc_notices
from shiny_alpha.portfolio.construction import configured_constructor
from shiny_alpha.research.accounting import number
from shiny_alpha.research.readiness import check_files
from shiny_alpha.strategies.registry import STRATEGIES, strategy_definition


def _name(value):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value):
        raise ValueError("Use a short strategy name with letters, numbers, hyphens, or underscores.")
    return value.lower()


def _run_manifest(paths, location):
    if location.lower().startswith("file:"):
        uri = urlsplit(location)
        if uri.netloc not in ("", "localhost") or uri.query or uri.fragment:
            raise ValueError("Use a local backtest folder or its file URI.")
        location = unquote(uri.path)
        if re.match(r"^/[a-zA-Z]:/", location):
            location = location[1:]
    if re.match(r"^[a-zA-Z]:[\\/]", location) and os.name != "nt":
        windows = PureWindowsPath(location)
        location = str(Path("/mnt", windows.drive[0].lower(), *windows.parts[1:]))
    folder = Path(location).expanduser().resolve()
    if folder.name == "manifest.json":
        folder = folder.parent
    root = (paths.data / "experiments/backtests").resolve()
    if not folder.is_relative_to(root) or len(folder.relative_to(root).parts) != 2:
        raise ValueError("Use the run folder printed by backtest inside this project's data/experiments/backtests.")
    return folder / "manifest.json"


def _profile_folder(paths, name):
    return paths.data / "deployment/frozen_strategies" / _name(name)


def _config(values):
    options = dict(values)
    for key in ("start", "end"):
        options[key] = date.fromisoformat(options[key])
    for key in ("category_terms", "tickers"):
        if key in options:
            options[key] = tuple(options[key])
    return BacktestConfig(**options)


def _frozen_configuration(config):
    strategy = strategy_definition(config.strategy)
    signal_parameters = {key for definition in STRATEGIES.values() for key in definition.signal_parameters}
    inactive = signal_parameters.difference(strategy.signal_parameters)

    overnight = strategy.execution_model == "close_to_open"
    if not overnight:
        inactive.add("tickers")
    if config.sizing_mode != "fixed_notional" or not overnight:
        inactive.add("daily_budget")
    if config.sizing_mode != "fixed_notional" or overnight:
        inactive.add("entry_budget")
    if config.macro_regime != "ridge":
        inactive.add("macro_ridge_penalty")
    if config.macro_regime not in {"ridge", "arima"}:
        inactive.add("macro_horizon_months")

    options = config.to_dict()
    options.update(macro_regime=config.macro_regime, cash_policy=config.cash_policy)
    return {key: value for key, value in options.items() if key not in inactive}


def freeze_strategy(paths, name, location):
    source_path = _run_manifest(paths, location)
    source_bytes = source_path.read_bytes()
    source = json.loads(source_bytes)
    if source.get("status") != "complete" or source.get("accounting", {}).get("status") != "passed":
        raise ValueError("Freeze a completed run with passed independent accounting.")
    if source.get("source_run_id") != source_path.parent.parent.name:
        raise ValueError("The saved run does not match its snapshot folder.")
    config = _config(source["configuration"])
    fee = (paths.code / config.fee_config).expanduser().resolve()
    overrides = (paths.code / config.outcome_overrides).expanduser().resolve() if config.outcome_overrides else None
    inputs = {"fees.toml": (fee, source["fee_profile_sha256"])}
    if overrides is not None:
        inputs["outcomes.toml"] = (overrides, source["outcome_overrides_sha256"])
    folder = _profile_folder(paths, name)
    with exclusive_lock(paths.data / "cache/locks/frozen-strategies.lock"):
        if folder.exists():
            raise ValueError(f"Frozen strategy {folder.name} already exists. Choose a new name for a new version.")
        folder.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".freeze-", dir=folder.parent) as work:
            stage = Path(work) / folder.name
            stage.mkdir()
            for filename, (original, expected) in inputs.items():
                payload = original.read_bytes()
                if hashlib.sha256(payload).hexdigest() != expected:
                    raise ValueError(f"The original {filename} inputs changed. Restore the inputs or freeze a new completed run.")
                (stage / filename).write_bytes(payload)
            frozen = {
                "schema_version": 1, "name": folder.name, "created_at": utc_now(),
                "configuration": _frozen_configuration(config),
                "cost_scenario": source.get("cost_scenario", "standard"),
                "requested_slippage_bps": source.get("requested_slippage_bps", config.slippage_bps),
                "source": {
                    "snapshot": source["source_run_id"], "run": source_path.parent.name,
                    "manifest_sha256": hashlib.sha256(source_bytes).hexdigest(),
                    "last_session": source["metrics"]["end"],
                    "normalized_manifest_sha256": source["normalized_manifest_sha256"],
                    "fred_snapshot": source.get("fred_snapshot"),
                    "code_sha256": source.get("runtime", {}).get("code_sha256"),
                },
                "pinned_inputs": {filename: expected for filename, (_, expected) in inputs.items()},
            }
            write_json(stage / "strategy.json", frozen)
            (stage / "strategy.sha256").write_text(checksum(stage / "strategy.json") + "\n", encoding="ascii")
            stage.rename(folder)
    return folder / "strategy.json"


def _load(paths, name):
    folder = _profile_folder(paths, name)
    file = folder / "strategy.json"
    content = file.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if digest != (folder / "strategy.sha256").read_text(encoding="ascii").strip():
        raise ValueError("The frozen strategy changed. Freeze a new version to change its settings.")
    frozen = json.loads(content)
    if frozen.get("schema_version") != 1 or frozen.get("name") != folder.name:
        raise ValueError("Unrecognized frozen strategy version.")
    inputs = frozen["pinned_inputs"]
    if checksum(folder / "fees.toml") != inputs["fees.toml"]:
        raise ValueError("The frozen fee profile changed.")
    overrides = folder / "outcomes.toml" if "outcomes.toml" in inputs else None
    if overrides and checksum(overrides) != inputs["outcomes.toml"]:
        raise ValueError("The frozen outcome overrides changed.")
    relative = Path("..") / folder.relative_to(paths.root)
    config = replace(_config(frozen["configuration"]), fee_config=(relative / "fees.toml").as_posix(),
                     outcome_overrides=(relative / "outcomes.toml").as_posix() if overrides else "")
    lineage = {"name": folder.name, "sha256": digest, "origin": frozen["source"]}
    return frozen, config, lineage


def _normalized(paths, snapshot):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", snapshot):
        raise ValueError("Use a Sharadar snapshot ID.")
    manifest, data = latest_normalization(paths, snapshot)
    matching_research_check(paths, snapshot, manifest, data)
    return manifest, data


def extend_strategy(paths, name, snapshot, end, *, fred_snapshot=None, generate_pdf=True, emit=print):
    frozen, config, lineage = _load(paths, name)
    last = date.fromisoformat(frozen["source"]["last_session"])
    if end <= last:
        raise ValueError(f"Choose an end date after the frozen run's last session, {last}.")
    _, normalized = _normalized(paths, snapshot)
    with ResearchCatalog(paths, catalog_path(paths, normalized), config.memory_limit, config.threads) as catalog:
        (covered,) = catalog.connection.execute("SELECT max(date) FROM funds WHERE ticker=? AND date<=?",
                                                [config.benchmark, end]).fetchone()
    if covered is None or covered <= last:
        raise ValueError(f"The selected snapshot has no benchmark sessions after {last} through {end}.")
    config = replace(config, end=end, slippage_bps=frozen["requested_slippage_bps"])
    return run_backtest(paths, snapshot, config, fred_snapshot=fred_snapshot,
                        cost_scenario=frozen["cost_scenario"], generate_pdf=generate_pdf,
                        frozen_strategy=lineage, emit=emit)


def _write_csv(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=headers)
        writer.writeheader()
        writer.writerows(rows)


def _allocation_table(headers, rows):
    widths = [max(4, max(map(len, column))) for column in zip(headers, *rows, strict=True)]
    divider = ["-" * width if index == 1 else "-" * (width - 1) + ":"
               for index, width in enumerate(widths)]
    return ["| " + " | ".join(cell.ljust(width) if index == 1 else cell.rjust(width)
                              for index, (cell, width) in enumerate(zip(row, widths, strict=True))) + " |"
            for row in (headers, divider, *rows)]


def _account_plan(config, fee_profile, asof, holdings_file, quotes_file, cash, signal_rows, reserve):
    holdings = snapshot_rows(holdings_file, asof, "quantity")
    quotes = snapshot_rows(quotes_file, asof, "price")
    cash = number({"cash": cash}, "cash")
    if cash < 0:
        raise ValueError("Account cash cannot be negative.")
    symbols = set(holdings) | {row["ticker"] for row in signal_rows}
    if missing := symbols - set(quotes):
        raise ValueError("Missing same-date quotes: " + ", ".join(sorted(missing)))
    nav = cash + sum((shares * quotes[ticker] for ticker, shares in holdings.items()), Decimal(0))
    if nav <= 0:
        raise ValueError("Account equity must be positive.")
    fees, _ = MoomooMalaysiaFees.load(fee_profile)
    priority = [row["ticker"] for row in signal_rows]
    budgets = {row["ticker"]: nav * row["equity_weight"] for row in signal_rows}
    desired = {ticker: (budgets.get(ticker, Decimal(0)) / quotes[ticker]).to_integral_value(rounding=ROUND_FLOOR)
               for ticker in sorted(symbols)}
    orders, closing_cash = draft_orders(holdings, desired, quotes, cash, asof, nav, reserve, fees,
                                        config.slippage_bps, priority=priority)
    projected = dict(holdings)
    for row in orders:
        if row["status"] == "draft_not_submitted":
            ticker = row["ticker"]
            change = row["quantity"] if row["side"] == "buy" else -row["quantity"]
            projected[ticker] = projected.get(ticker, Decimal(0)) + change
    for row in signal_rows:
        ticker = row["ticker"]
        row.update(target_usd=budgets[ticker], reference_quote=quotes[ticker],
                   shares_held=holdings.get(ticker, 0), target_shares=desired[ticker],
                   estimated_shares_after_draft=projected.get(ticker, 0))
    return orders, {
        "equity_usd": nav, "starting_cash_usd": cash, "reserved_usd": nav * reserve,
        "estimated_cash_after_drafts_usd": closing_cash,
        "estimated_draft_fees_usd": sum((row["estimated_fees"] for row in orders
                                         if row["status"] == "draft_not_submitted"), Decimal(0)),
        "blocked_orders": sum(row["status"] == "blocked" for row in orders),
    }


def plan_strategy(paths, name, snapshot, asof, *, fred_snapshot=None, holdings=None, quotes=None, cash=None, equity=None):
    frozen, config, lineage = _load(paths, name)
    if config.strategy not in {"momentum", "composite_momentum"} or config.rebalance != "monthly" or config.sizing_mode != "compound":
        raise ValueError("Account plans require frozen monthly compound momentum or composite momentum.")
    if equity is not None:
        if any(item is not None for item in (holdings, quotes, cash)):
            raise ValueError("Use --equity for a sizing preview or --holdings, --quotes and --cash for an account draft.")
        try:
            equity = number({"equity": equity}, "equity")
        except (ValueError, InvalidOperation):
            raise ValueError("--equity must be a positive USD amount.") from None
        if equity <= 0:
            raise ValueError("--equity must be a positive USD amount.")
    if any(item is not None for item in (holdings, quotes, cash)) and not all(
        item is not None for item in (holdings, quotes, cash)
    ):
        raise ValueError("Supply --holdings, --quotes and --cash together, or omit them for a model-only plan.")
    if fred_snapshot is not None and not config.uses_fred:
        raise ValueError("This frozen strategy has no enabled FRED policy.")
    # Limit the indicator decision dates. CatalogMarket retains earlier price history for the frozen lookbacks.
    config = replace(config, start=asof - timedelta(days=10), end=asof)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", snapshot):
        raise ValueError("Use a Sharadar snapshot ID.")
    with exclusive_lock(paths.data / "cache/locks" / f"retain-{snapshot}.lock"):
        normalized_path, normalized = _normalized(paths, snapshot)
        data_hash = checksum(normalized_path)
        tables = backtest_tables(config)
        check_files(normalized_path.parent, {"tables": {key: normalized["tables"][key] for key in tables}}, True)
        with ResearchCatalog(paths, catalog_path(paths, normalized), config.memory_limit, config.threads) as catalog:
            market = CatalogMarket(catalog, config)
            if asof not in market.dates:
                raise ValueError(f"{asof} has no benchmark close in this snapshot.")
            macro_source = (resolve_macro_snapshot(paths, fred_snapshot, required_series=required_macro_series(config))
                            if config.uses_fred else None)
            _, signal = build_signal(market, config, macro_source)
            policy = build_cash_policy(market, config, macro_source)
            notice_file = paths.code / "configs/data/otc_notices.toml"
            notices = load_otc_notices(notice_file) if normalized.get("provider") == "sharadar_direct" else {}
            nav = equity if equity is not None else Decimal(0)
            preview = next_monthly_rebalance(asof, Portfolio(nav, {}), nav, market, signal,
                                             configured_constructor(config), config,
                                             fees=None, otc_notices=notices, cash_policy=policy)
            if macro_source is not None:
                macro_source.verify()
        if checksum(normalized_path) != data_hash:
            raise ValueError("The normalized manifest changed during planning.")
    if preview["status"] != "ready":
        raise ValueError(preview.get("reason", f"{asof} is not a month-end benchmark close."))
    if not preview["positions"]:
        raise ValueError("The frozen strategy selected no stocks. Inspect the decision data before drafting account orders.")
    reserve = Decimal(str(preview["cash_target"]))
    picks = []
    for row in preview.pop("positions"):
        weight = Decimal(str(row["weight"]))
        pick = {"rank": row["rank"], "ticker": row["ticker"], "score": row["score"],
                "volatility": row["volatility"], "decision_close": row["decision_close"],
                "stock_weight": weight, "equity_weight": weight * (1 - reserve)}
        if equity is not None:
            shares = Decimal(row["target_shares"])
            pick.update(target_usd=equity * pick["equity_weight"], target_shares=shares,
                        estimated_value_usd=shares * Decimal(row["decision_close"]))
        picks.append(pick)
    preview.pop("decision_equity")
    cash_weight = max(Decimal(0), 1 - sum(row["equity_weight"] for row in picks))
    cash_allocation = {"equity_weight": cash_weight}
    if equity is not None:
        cash_allocation.update(target_usd=equity * cash_weight,
                               estimated_value_usd=equity - sum(row["estimated_value_usd"] for row in picks))
    account, orders, input_hashes = None, [], {}
    if holdings is not None:
        if frozen["cost_scenario"] != "standard":
            raise ValueError("Freeze a standard-fee backtest before drafting account orders.")
        input_files = {"holdings": holdings, "quotes": quotes}
        input_hashes = {key: checksum(file) for key, file in input_files.items()}
        orders, account = _account_plan(config, paths.code / config.fee_config,
                                        asof, holdings, quotes, cash, picks, reserve)
        cash_allocation["target_usd"] = account["equity_usd"] * cash_weight
        if input_hashes != {key: checksum(file) for key, file in input_files.items()}:
            raise ValueError("Account inputs changed while planning.")
    record = {"schema_version": 1, "frozen_strategy": lineage,
              "snapshot": snapshot, "normalization_id": normalized["normalization_id"],
              "normalized_manifest_sha256": data_hash, "fred_inputs": macro_source.provenance(paths) if macro_source else None,
              "runtime": runtime_provenance(paths), "decision": preview, "picks": picks,
              "preview_equity_usd": equity, "cash_allocation": cash_allocation, "account": account,
              "account_input_hashes": input_hashes, "orders": orders}
    serial = json.loads(json.dumps(record, default=str))
    fingerprint = hashlib.sha256(json.dumps(serial, sort_keys=True).encode()).hexdigest()[:20]
    output = _profile_folder(paths, name) / "plans" / f"{asof}-{fingerprint}"
    with exclusive_lock(paths.data / "cache/locks/frozen-plans.lock"):
        if (output / "plan.json").is_file():
            return output / "plan.json"
        output.mkdir(parents=True, exist_ok=True)
        _write_csv(output / "picks.csv", tuple(picks[0]), picks)
        if account is not None:
            _write_csv(output / "orders.csv", DRAFT_COLUMNS, orders)
        execution = preview["execution_date"] or "the next benchmark session"
        lines = [f"# {_name(name)} rebalance", "", f"Decision close {asof}. Intended execution at {execution} open.",
                 f"Model cash target **{reserve:.2%}**.", ""]
        if regime := preview.get("macro_regime"):
            lines.extend([f"Macro regime **{regime}**.", ""])
        if equity is not None:
            lines.extend([f"Equity USD {equity:,.2f}. Whole-share estimates use decision closes, before fees and slippage.", ""])
        headers = ["Rank", "Symbol", "Target %", "Close USD"]
        if equity is not None:
            headers.extend(["Target USD", "Shares", "Est. USD"])
        elif account is not None:
            headers.extend(["Budget USD", "Held shares", "Target shares", "Est. shares after drafts"])
        rows = []
        for row in picks:
            cells = [str(row["rank"]), row["ticker"], f"{row['equity_weight']:.2%}", str(row["decision_close"])]
            if equity is not None:
                cells.extend([f"{row['target_usd']:,.2f}", f"{row['target_shares']:f}",
                              f"{row['estimated_value_usd']:,.2f}"])
            elif account is not None:
                cells.extend([f"{row['target_usd']:,.2f}", f"{row['shares_held']:f}",
                              f"{row['target_shares']:f}", f"{row['estimated_shares_after_draft']:f}"])
            rows.append(cells)
        cash_cells = ["—", "Cash", f"{cash_weight:.2%}", "—"]
        if equity is not None:
            cash_cells.extend([f"{cash_allocation['target_usd']:,.2f}", "—",
                               f"{cash_allocation['estimated_value_usd']:,.2f}"])
        elif account is not None:
            cash_cells.extend([f"{cash_allocation['target_usd']:,.2f}", "—", "—", "—"])
        lines.extend(_allocation_table(headers, [*rows, cash_cells]))
        if account is not None:
            lines.extend(["", "## Account order draft", "",
                          f"Account equity USD {account['equity_usd']:,.2f}. "
                          f"Estimated cash after drafts USD {account['estimated_cash_after_drafts_usd']:,.2f}. "
                          f"Estimated fees USD {account['estimated_draft_fees_usd']:,.2f}.",
                          "", "All supplied positions are treated as belonging to this strategy. "
                          "Draft sales can fund later draft buys. Review actual quotes, settlement and fees in Moomoo.",
                          "", "| Action | Symbol | Shares | Est. fees USD | Status |",
                          "| --- | --- | ---: | ---: | --- |"])
            lines.extend(f"| {row['side']} | {row['ticker']} | {row['quantity']:f} | "
                         f"{row['estimated_fees']:,.2f} | {row['status']} {row['reason']} |" for row in orders)
        (output / "plan.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        write_json(output / "plan.json", {"created_at": utc_now(), **serial})
    return output / "plan.json"


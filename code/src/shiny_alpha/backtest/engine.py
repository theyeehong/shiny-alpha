"""Pure event loop: component implementations and data are injected."""

from contextlib import nullcontext
from datetime import date
from decimal import Decimal, ROUND_FLOOR
import math

from shiny_alpha.backtest.models import BacktestDataError, Portfolio, RebalancePlan
from shiny_alpha.execution.corporate_actions import (
    before_open, credit_dividends, distribution_per_raw_share,
    distribution_bounds_per_raw_share, opening_source_events, split_ratio_bounds,
    validate_spinoff_receipts,
)
from shiny_alpha.execution.fees.base import money
from shiny_alpha.execution.orders import affordable_shares, execute_plan, fill_order
from shiny_alpha.execution.otc_notices import notice_open_price
from shiny_alpha.portfolio.construction.base import AllocationContext
from shiny_alpha.portfolio.selection import select_portfolio
from shiny_alpha.strategies.rebalance import is_month_end_close, scheduled_decision


def create_plan(day, portfolio, nav, market, signal, allocator, config, emit, *,
                fees=None, blocked=(), measure=nullcontext, cash_policy=None):
    managed = config.rebalance == "daily"
    fixed = config.sizing_mode == "fixed_notional"
    exits = {}
    context = AllocationContext(day, market)
    with measure("signal_selection"):
        if managed:
            ranked, exits = signal.trade_intents(market, day, portfolio.positions.keys())
            kept = len(portfolio.positions) - len(exits)
            capacity = max(0, config.holdings - kept)
        else:
            ranked = signal.candidates(market, day)
            capacity = config.holdings
        if blocked:
            ranked = [item for item in ranked if item.security_id not in blocked]
        selected, signal_ranks, selection_metadata = select_portfolio(ranked, capacity, context, config)
    with measure("portfolio_allocation"):
        weights = ({item.ticker: 1 / config.holdings for item in selected} if fixed
                   else allocator.weights(selected, context))
    selected_names = {item.ticker for item in selected}
    max_weight = 1 / config.holdings if fixed else config.max_weight
    if not set(weights) <= selected_names or any(not math.isfinite(value) or value < 0 or value > max_weight + 1e-10
                                               for value in weights.values()) or sum(weights.values()) > 1 + 1e-10:
        raise ValueError("Portfolio constructor violated candidate, long-only or weight constraints.")
    with measure("price_lookup"):
        quotes = market.bars(day, selected_names | set(portfolio.positions))
    targets = {ticker: quantity if managed and ticker not in exits else Decimal(0)
               for ticker, quantity in portfolio.positions.items()}
    cash_decision = cash_policy.at(day) if cash_policy is not None else None
    reserve = money(cash_decision.cash_target if cash_decision is not None else config.cash_reserve)
    if managed and not fixed:
        projected_cash = portfolio.cash
        for ticker in exits:
            quantity = portfolio.positions[ticker]
            estimated_price = quotes[ticker].raw_close * (1 - money(config.slippage_bps) / 10000)
            projected_cash += quantity * estimated_price - fees.quote('sell', quantity, estimated_price).total
        entry_cash = max(Decimal(0), projected_cash - nav * reserve)
        weight_total = sum((money(weight) for weight in weights.values()), Decimal(0))
    for rank, item in enumerate(selected, 1):
        if item.ticker not in quotes:
            raise BacktestDataError("A ranked candidate has no decision-date quote.")
        weight = money(weights.get(item.ticker, 0))
        budget = nav * weight * (1 - reserve)
        if fixed and item.ticker in portfolio.positions:
            quantity = portfolio.positions[item.ticker]
        elif fixed:
            quantity = affordable_shares(money(config.entry_budget), quotes[item.ticker].raw_close,
                                         fees, config.slippage_bps)
        elif managed:
            budget = min(budget, entry_cash * weight / weight_total) if weight_total else Decimal(0)
            quantity = affordable_shares(budget, quotes[item.ticker].raw_close, fees, config.slippage_bps)
        else:
            quantity = (budget / quotes[item.ticker].raw_close).to_integral_value(rounding=ROUND_FLOOR)
        targets[item.ticker] = quantity
        emit("targets", {"decision_date": day, "execution_date": market.next_session(day), "rank": rank,
                         "ticker": item.ticker, "security_id": item.security_id, "score": item.score,
                         "volatility": item.volatility, "average_dollar_volume": item.average_dollar_volume,
                         "weight": weights.get(item.ticker, 0), "target_quantity": quantity,
                         "decision_close": quotes[item.ticker].raw_close, "eligible_count": len(ranked),
                         **({"signal_rank": signal_ranks[item.ticker]} if signal_ranks else {})})
    emit("decisions", {"decision_date": day, "execution_date": market.next_session(day),
                       "eligible_count": len(ranked), "selected_count": len(selected),
                       "allocation": config.allocation, "decision_equity": nav,
                       "strategy": config.strategy, "universe": config.universe,
                       **selection_metadata,
                       **getattr(allocator, "decision_metadata", {}),
                       **getattr(signal, "decision_metadata", {}),
                       **(cash_decision.ledger() if cash_decision is not None else {})})
    return RebalancePlan(day, targets, [item.ticker for item in selected], weights, quotes,
                         exit_reasons=exits, position_limit=config.holdings if managed or fixed else None,
                         entry_reason="indicator_entry" if managed else "rebalance")


def next_monthly_rebalance(day, portfolio, nav, market, signal, allocator, config, *,
                           fees, otc_notices=None, cash_policy=None):
    execution = market.next_session(day)
    if not is_month_end_close(day, execution):
        return {"status": "waiting_for_month_end", "last_session": day.isoformat()}

    blocked = {identity for identity, notice in (otc_notices or {}).items()
               if notice.active_on(day)
               and (notice.resume_on is None or execution is None or execution < notice.resume_on)}
    ranked, decision = {}, {}

    def capture(table, row):
        if table == "targets":
            ranked[row["ticker"]] = row
        else:
            decision.update(row)

    try:
        plan = create_plan(day, portfolio, nav, market, signal, allocator, config, capture,
                           fees=fees, blocked=blocked, cash_policy=cash_policy)
    except (BacktestDataError, ValueError) as error:
        return {"status": "unavailable", "decision_date": day.isoformat(), "reason": str(error)}

    rows = []
    tickers = plan.priority + sorted(set(plan.targets) - set(plan.priority))
    for ticker in tickers:
        held = portfolio.positions.get(ticker, Decimal(0))
        target = plan.targets[ticker]
        close = plan.quotes.get(ticker)
        rank = ranked.get(ticker, {})
        rows.append({"ticker": ticker, "security_id": market.security_id(ticker),
                     "rank": rank.get("rank"), "score": rank.get("score"),
                     "weight": plan.weights.get(ticker, 0),
                     "volatility": rank.get("volatility"),
                     "shares_held": held, "target_shares": target, "share_change": target - held,
                     "decision_close": close.raw_close if close is not None else None,
                     **({"signal_rank": rank["signal_rank"]} if "signal_rank" in rank else {})})

    def serialize(record):
        return {key: str(value) if isinstance(value, (Decimal, date)) else value
                for key, value in record.items()}

    decision.setdefault("cash_target", config.cash_reserve)
    return {"status": "ready", **serialize(decision),
            "execution_session": "open", "positions": [serialize(row) for row in rows]}


def _execute_notice_exits(day, portfolio, plan, bars, market, fees, slippage_bps, emit, notices):
    for ticker in sorted(portfolio.positions):
        notice = notices.get(market.security_id(ticker))
        if notice is None:
            continue
        if day > notice.last_exchange_session:
            raise BacktestDataError(f"No eligible exchange exit for {ticker} on {day}; "
                                    "shares remain held after the notice's exit deadline.")
        # Freeze any regular order for this holding. Only an exchange-session
        # opening observation can execute the policy's full-position sale.
        reference = notice_open_price(bars.get(ticker))
        if reference is not None:
            fill_order(portfolio, ticker, "sell", portfolio.positions[ticker], reference,
                       fees, slippage_bps, day, market, emit,
                       decision_date=notice.publication_date, decision_session="announcement",
                       sizing_assumption="full_held_position", reason=notice.order_reason)
        if plan:
            plan.targets[ticker] = portfolio.positions.get(ticker, Decimal(0))


def simulate(market, config, signal, allocator, fees, overrides, emit, progress=lambda message: None, *,
             source_dividend_basis=None, otc_notices=None, measure=nullcontext, cash_policy=None):
    portfolio = Portfolio(money(config.initial_capital), {})
    previous_day = market.previous_session(market.dates[0])
    otc_notices = otc_notices or {}
    entry_budget = money(config.entry_budget) if config.sizing_mode == "fixed_notional" else None
    blocked = {identity for identity, notice in otc_notices.items() if notice.active_on(previous_day)
               and (notice.resume_on is None or market.dates[0] < notice.resume_on)}
    plan = None
    if config.rebalance != "quarterly" or scheduled_decision(previous_day, market.dates[0], config.rebalance):
        with measure("trade_planning"):
            plan = create_plan(previous_day, portfolio, portfolio.cash, market, signal, allocator, config, emit,
                               fees=fees, blocked=blocked, measure=measure, cash_policy=cash_policy)
    previous_held_bars = {}
    benchmark_first = market.benchmark[market.dates[0]]
    benchmark_open = money(benchmark_first.open) * money(benchmark_first.closeadj) / money(benchmark_first.close)
    if benchmark_open <= 0:
        raise BacktestDataError("Unusable first benchmark opening price.")
    for index, day in enumerate(market.dates):
        notices = {identity: notice for identity, notice in otc_notices.items() if notice.active_on(day)}
        expired = {identity for identity, notice in otc_notices.items()
                   if notice.resume_on and previous_day < notice.resume_on <= day}
        if expired:
            for ticker in portfolio.positions:
                if market.security_id(ticker) in expired:
                    raise BacktestDataError(f"{ticker} remained held through the announced spinoff restriction.")
        if plan and notices:
            for ticker, target in plan.targets.items():
                held = portfolio.positions.get(ticker, Decimal(0))
                if target <= held:
                    continue
                security_id = market.security_id(ticker)
                notice = notices.get(security_id)
                if notice is not None:
                    emit("orders", {"date": day, "decision_date": plan.decision_date, "ticker": ticker,
                                    "security_id": security_id, "side": "buy",
                                    "quantity": target - held, "status": "rejected",
                                    "reason": notice.order_reason})
                    plan.targets[ticker] = held
        prior_positions = dict(portfolio.positions)
        references = dict(previous_held_bars)
        if plan:
            references.update(plan.quotes)
        # Ranked candidates can have zero targets under whole-share sizing.
        # Match before_open's held-or-wanted rule so an unheld zero target
        # cannot create a false missing-action error. Held sell targets stay
        # active even when their desired ending quantity is zero.
        active = {ticker for ticker, quantity in prior_positions.items() if quantity > 0}
        if plan:
            active.update(ticker for ticker, quantity in plan.targets.items() if quantity > 0)
        with measure("corporate_action_lookup"):
            events, event_tickers = opening_source_events(market, previous_day, day, active)
            # Manual overrides retain their explicitly researched effective dates.
            events += [item for item in overrides if previous_day < item.date <= day and item.ticker in event_tickers]
        with measure("corporate_action_processing"):
            spin_receipts = []
            ratios, entitlements, closed = before_open(portfolio, plan, events, day, emit, spinoff_receipts=spin_receipts)
        needed = active | set(portfolio.positions) | set(entitlements)
        with measure("price_lookup"):
            bars = market.bars(day, needed)
        with measure("price_adjustment_checks"):
            noncash = validate_spinoff_receipts(spin_receipts, references, bars, entitlements, config, day, emit,
                                                source_basis=source_dividend_basis)
            for ticker in active - closed:
                reference, current = references.get(ticker), bars.get(ticker)
                if reference is None or current is None:
                    continue
                observed = reference.factor / current.factor
                expected = ratios.get(ticker, 1.0)
                lower, upper = split_ratio_bounds(reference, current, config.source_price_tick)
                closest = min(max(expected, lower), upper)
                if not math.isclose(closest, expected, rel_tol=0.003, abs_tol=0.003):
                    raise BacktestDataError(f"Unexplained split-factor change for {ticker} on {day}: implied ratio {observed:.9g}, source-rounding range [{lower:.9g}, {upper:.9g}], action ratio {expected:.9g}. Review missing/incorrect split actions or price adjustments.")
                if not math.isclose(observed, expected, rel_tol=0.003, abs_tol=0.003):
                    emit("actions", {"date": day, "ticker": ticker, "action": "split_factor_rounding",
                                     "ratio": expected, "cash": 0,
                                     "reason": f"Implied ratio {observed:.9g}; source-rounding range [{lower:.9g}, {upper:.9g}] under source_price_tick={config.source_price_tick:g}. Supplied action ratio {expected:.9g} accepted within source precision plus residual tolerance; no inferred share change."})
        with measure("order_execution"):
            if plan and entry_budget is not None:
                entry_count = sum(plan.targets[ticker] > portfolio.positions.get(ticker, Decimal(0))
                                  for ticker in plan.priority)
                if entry_count:
                    cash_target = entry_count * entry_budget
                    change = cash_target - portfolio.cash
                    if change:
                        portfolio.cash = cash_target
                        emit("funding", {"date": day, "session": "open", "amount": change,
                                         "cash_after": cash_target, "reason": "fixed_entry_budget_reset"})
            if notices:
                _execute_notice_exits(day, portfolio, plan, bars, market, fees, config.slippage_bps, emit, notices)
            if plan:
                execute_plan(portfolio, plan, bars, fees, config.slippage_bps, day, market, emit,
                             entry_budget=entry_budget)
        with measure("corporate_action_processing"):
            credit_dividends(portfolio, entitlements, references, bars, config, day, emit,
                             noncash_distributions=noncash, source_basis=source_dividend_basis)
            for ticker, quantity in prior_positions.items():
                if quantity and ticker not in closed and ticker not in entitlements and ticker not in noncash:
                    if ticker in bars and ticker in references:
                        distribution = distribution_per_raw_share(references[ticker], bars[ticker])
                        lower, upper = distribution_bounds_per_raw_share(references[ticker], bars[ticker], config.source_price_tick)
                        if lower > 0.02 or upper < -0.02:
                            raise BacktestDataError(f"Unexplained adjusted-price distribution for held {ticker} on {day}: implied {distribution:.6g} USD/raw share, source-rounding range [{lower:.6g}, {upper:.6g}]. Review missing actions or adjustment inconsistencies.")
                        if abs(distribution) > 0.02:
                            emit("actions", {"date": day, "ticker": ticker, "action": "adjusted_price_rounding",
                                             "quantity": quantity, "cash": 0,
                                             "reason": f"Implied {distribution:.6g} USD/raw share; range [{lower:.6g}, {upper:.6g}] under source_price_tick={config.source_price_tick:g}. Within rounding range plus USD 0.02 residual tolerance; no distribution cash inferred."})
        with measure("portfolio_valuation"):
            nav = portfolio.equity(bars)
            benchmark = money(config.initial_capital) * money(market.benchmark[day].closeadj) / benchmark_open
            emit("equity", {"date": day, "cash": portfolio.cash, "positions_value": nav - portfolio.cash,
                            "equity": nav, "benchmark_equity": benchmark, "positions": len(portfolio.positions)})
            for ticker, quantity in sorted(portfolio.positions.items()):
                emit("holdings", {"date": day, "ticker": ticker, "security_id": market.security_id(ticker),
                                  "quantity": quantity, "raw_close": bars[ticker].raw_close,
                                  "market_value": quantity * bars[ticker].raw_close})
        previous_held_bars = {ticker: bars[ticker] for ticker in portfolio.positions}
        next_day = market.next_session(day)
        plan = None
        if index + 1 < len(market.dates) and scheduled_decision(day, next_day, config.rebalance):
            blocked = {identity for identity, notice in notices.items()
                       if notice.resume_on is None or next_day < notice.resume_on}
            with measure("trade_planning"):
                plan = create_plan(day, portfolio, nav, market, signal, allocator, config, emit,
                                   fees=fees, blocked=blocked, measure=measure, cash_policy=cash_policy)
        previous_day = day
        if (index + 1) % 252 == 0:
            progress(f"Backtest through {day}: equity USD {nav:,.2f}")
    return portfolio

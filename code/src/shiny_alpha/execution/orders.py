"""Fixed prior-close share targets, next-session fills and cash constraints."""

from decimal import Decimal, ROUND_FLOOR

from shiny_alpha.backtest.models import BacktestDataError
from shiny_alpha.execution.fees.base import money


def fill_order(portfolio,ticker,side,quantity,reference,fees,slippage_bps,day,market,emit,*,
               decision_date,execution_session='open',decision_session='close',sizing_assumption='fixed_prior_close_target',
               reason='rebalance', entry_budget=None):
    quantity,reference=money(quantity),money(reference)
    if side not in {'buy','sell'} or execution_session not in {'open','close'} or quantity<=0 or reference<=0:
        raise ValueError('A fill needs positive quantity/price and a valid side/session.')
    held=portfolio.positions.get(ticker,Decimal(0))
    if (side=='buy' and quantity!=quantity.to_integral_value()) or (side=='sell' and quantity>held):
        raise BacktestDataError('Fill violates whole-share buys or long-only holdings.')
    common={'date':day,'decision_date':decision_date,'ticker':ticker,'security_id':market.security_id(ticker),
        'side':side,'quantity':quantity,'execution_session':execution_session,'decision_session':decision_session,
        'reference_price':reference,'sizing_assumption':sizing_assumption}
    if execution_session=='open':
        common['reference_open']=reference
    direction=Decimal(1) if side=='buy' else Decimal(-1)
    price=reference*(1+direction*money(slippage_bps)/10000)
    quote=fees.quote(side,quantity,price)
    notional=quantity*price
    required=notional+quote.total if side=='buy' else quote.total-notional
    if side == "buy" and entry_budget is not None and required > entry_budget:
        emit("orders", {**common, "status": "rejected", "reason": "entry_budget_exceeded_at_open",
                        "fill_price": price, "fees": quote.total})
        return False
    if required>portfolio.cash:
        emit('orders',{**common,'status':'rejected','reason':'insufficient_cash_at_fill','fill_price':price,'fees':quote.total})
        return False
    portfolio.cash-=required
    portfolio.positions[ticker]=held+direction*quantity
    emit('orders',{**common,'status':'filled','reason':reason,'fill_price':price,'notional':notional,'fees':quote.total,
        'slippage_cost':quantity*abs(price-reference),'cash_after':portfolio.cash,
        **{f'fee_{name}':value for name,value in quote.components.items()}})
    if portfolio.positions[ticker]<0 or portfolio.cash<0:
        raise RuntimeError('Fill violated long-only cash funding.')
    portfolio.compact()
    return True


def affordable_shares(budget,reference,fees,slippage_bps):
    price=money(reference)*(1+money(slippage_bps)/10000)
    low,high=0,int(money(budget)//price)
    while low<high:
        middle=(low+high+1)//2
        required=middle*price+fees.quote('buy',middle,price).total
        if required<=budget:
            low=middle
        else:
            high=middle-1
    return Decimal(low)


def execute_plan(portfolio, plan, bars, fees, slippage_bps, day, market, emit, *, entry_budget=None):
    targets = plan.targets
    names = set(portfolio.positions) | set(targets)
    sells = sorted(name for name in names if portfolio.positions.get(name, Decimal(0)) > targets.get(name, Decimal(0)))
    buys = [name for name in plan.priority if targets.get(name, Decimal(0)) > portfolio.positions.get(name, Decimal(0))]
    for side, tickers in (("sell", sells), ("buy", buys)):
        for ticker in tickers:
            held = portfolio.positions.get(ticker, Decimal(0))
            difference = targets.get(ticker, Decimal(0)) - held
            quantity = -difference if side == "sell" else difference.to_integral_value(rounding=ROUND_FLOOR)
            if quantity <= 0:
                continue
            common = {"date": day, "decision_date": plan.decision_date, "ticker": ticker,
                      "security_id": market.security_id(ticker), "side": side, "quantity": quantity}
            if side == "buy" and not held and plan.position_limit is not None and len(portfolio.positions) >= plan.position_limit:
                emit("orders", {**common, "status": "rejected", "reason": "position_limit_at_fill"})
                continue
            if ticker not in bars:
                emit("orders", {**common, "status": "rejected", "reason": "no_execution_bar"})
                continue
            try:
                reference = bars[ticker].raw_open
            except (BacktestDataError, ValueError):
                emit("orders", {**common, "status": "rejected", "reason": "unusable_open"})
                continue
            reason = plan.entry_reason if side == "buy" else plan.exit_reasons.get(ticker, "rebalance")
            fixed_buy = side == "buy" and entry_budget is not None
            fill_order(portfolio,ticker,side,quantity,reference,fees,slippage_bps,day,market,emit,
                       decision_date=plan.decision_date,reason=reason, entry_budget=entry_budget,
                       sizing_assumption="fixed_prior_close_budget" if fixed_buy else "fixed_prior_close_target")
    portfolio.compact()

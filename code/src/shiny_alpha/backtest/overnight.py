"""Reusable regular-close entry / next-regular-open exit portfolio simulation."""
from decimal import Decimal
import math
from shiny_alpha.backtest.models import Portfolio,BacktestDataError
from shiny_alpha.execution.fees.base import money
from shiny_alpha.execution.orders import fill_order,affordable_shares
from shiny_alpha.execution.corporate_actions import (opening_source_events,before_open,split_ratio_bounds,
    distribution_bounds_per_raw_share,credit_dividends,validate_spinoff_receipts)
from shiny_alpha.portfolio.construction.base import AllocationContext


def simulate_overnight(market,config,signal,allocator,fees,overrides,emit,progress=lambda _:None,*,source_dividend_basis=None):
    portfolio=Portfolio(money(config.initial_capital),{})
    fixed=config.sizing_mode=='fixed_notional'
    def fund_cash(target,day,session,reason):
        amount=target-portfolio.cash
        if amount:
            portfolio.cash+=amount
            emit('funding',{'date':day,'session':session,'amount':amount,'cash_after':portfolio.cash,'reason':reason})
    references={}
    previous_day=None
    anchor=money(market.benchmark[market.dates[0]].closeadj)
    if anchor<=0:
        raise BacktestDataError('Invalid initial benchmark close.')
    for index,day in enumerate(market.dates):
        prior=dict(portfolio.positions)
        active=set(prior)
        events=[]
        if previous_day is not None:
            events,_=opening_source_events(market,previous_day,day,active)
            events += [item for item in overrides if previous_day<item.date<=day and item.ticker in active]
        spin=[]
        ratios,entitlements,closed=before_open(portfolio,None,events,day,emit,spinoff_receipts=spin)
        names=active|set(portfolio.positions)|set(config.tickers)|set(entitlements)
        bars=market.bars(day,names)
        noncash=validate_spinoff_receipts(spin,references,bars,entitlements,config,day,emit,
                                          source_basis=source_dividend_basis)
        for ticker in active-closed:
            if ticker not in bars or ticker not in references:
                raise BacktestDataError(f'Missing overnight opening/closing reference for held {ticker} on {day}.')
            lower,upper=split_ratio_bounds(references[ticker],bars[ticker],config.source_price_tick)
            expected=ratios.get(ticker,1)
            if not math.isclose(min(max(expected,lower),upper),expected,rel_tol=.003,abs_tol=.003):
                raise BacktestDataError(f'Unexplained overnight split-factor change for {ticker} on {day}.')
            if ticker not in entitlements and ticker not in noncash:
                lower,upper=distribution_bounds_per_raw_share(references[ticker],bars[ticker],config.source_price_tick)
                if lower>.02 or upper<-.02:
                    raise BacktestDataError(f'Unexplained overnight distribution for {ticker} on {day}.')
        # Opening liquidation is mandatory; no stale-price or delayed exit.
        if fixed:
            required=Decimal(0)
            for ticker,quantity in portfolio.positions.items():
                if ticker not in bars:
                    raise BacktestDataError(f'Missing tradable opening bar for held {ticker} on {day}.')
                price=bars[ticker].raw_open*(1-money(config.slippage_bps)/10000)
                required+=max(Decimal(0),fees.quote('sell',quantity,price).total-quantity*price)
            if required>portfolio.cash:
                fund_cash(required,day,'open','mandatory_exit_fee_top_up')
        for ticker,quantity in sorted(portfolio.positions.copy().items()):
            if ticker not in bars or bars[ticker].volume is None or bars[ticker].volume<=0:
                raise BacktestDataError(f'Missing tradable opening bar for held {ticker} on {day}.')
            if not fill_order(portfolio,ticker,'sell',quantity,bars[ticker].raw_open,fees,config.slippage_bps,day,market,emit,
                    decision_date=previous_day,reason='scheduled_next_open_exit'):
                raise BacktestDataError('Cash is insufficient to pay the mandatory opening exit fees.')
        # Last session closes existing round trips; it cannot open an unpaired one.
        if index+1<len(market.dates):
            ranked=signal.candidates(market,day)
            weights=allocator.weights(ranked,AllocationContext(day,market))
            if (not set(weights)<={item.ticker for item in ranked}
                    or any(not math.isfinite(w) or w<0 or w>config.max_weight+1e-10 for w in weights.values())
                    or sum(weights.values())>1+1e-10):
                raise ValueError('Overnight allocation violated basket, cap or long-only limits.')
            if fixed and any(weight > 0 for weight in weights.values()):
                fund_cash(money(config.daily_budget),day,'close','fixed_daily_budget_reset')
            available=portfolio.cash
            phase={'execution_session':'close','decision_session':'close','sizing_assumption':'idealized_close_sizing'}
            emit('decisions',{'decision_date':day,'execution_date':day,'eligible_count':len(ranked),'selected_count':len(ranked),
                'allocation':config.allocation,'decision_equity':available,'strategy':config.strategy,'universe':config.universe,**phase})
            for rank,item in enumerate(ranked,1):
                bar=bars[item.ticker]
                reference=bar.raw_close
                budget=min(portfolio.cash,available*money(weights.get(item.ticker,0))*(1-money(config.cash_reserve)))
                quantity=affordable_shares(budget,reference,fees,config.slippage_bps)
                emit('targets',{'decision_date':day,'execution_date':day,'rank':rank,'ticker':item.ticker,'security_id':item.security_id,
                    'score':item.score,'volatility':item.volatility,'average_dollar_volume':item.average_dollar_volume,
                    'weight':weights.get(item.ticker,0),'target_quantity':quantity,'decision_close':reference,'eligible_count':len(ranked),**phase})
                if quantity<=0 or bar.volume is None or bar.volume<=0:
                    emit('orders',{'date':day,'decision_date':day,'ticker':item.ticker,'security_id':item.security_id,'side':'buy',
                        'quantity':quantity,'status':'rejected','reason':'unaffordable_whole_share' if quantity<=0 else 'no_trade_volume',
                        'reference_price':reference,**phase})
                    continue
                if not fill_order(portfolio,item.ticker,'buy',quantity,reference,fees,config.slippage_bps,day,market,emit,
                        decision_date=day,reason='scheduled_close_entry',**phase):
                    raise RuntimeError('A fee-inclusive affordable closing target failed cash validation.')
        # Entitlement belongs to entering overnight holders, even after their sale.
        # New ex-date close purchases are not entitled. Cash arrives only after buys.
        credit_dividends(portfolio,entitlements,references,bars,config,day,emit,noncash_distributions=noncash,source_basis=source_dividend_basis)
        nav=portfolio.equity(bars)
        emit('equity',{'date':day,'cash':portfolio.cash,'positions_value':nav-portfolio.cash,'equity':nav,
            'benchmark_equity':money(config.initial_capital)*money(market.benchmark[day].closeadj)/anchor,'positions':len(portfolio.positions)})
        for ticker,quantity in sorted(portfolio.positions.items()):
            emit('holdings',{'date':day,'ticker':ticker,'security_id':market.security_id(ticker),'quantity':quantity,
                'raw_close':bars[ticker].raw_close,'market_value':quantity*bars[ticker].raw_close})
        references={ticker:bars[ticker] for ticker in portfolio.positions}
        previous_day=day
        if (index+1)%252==0:
            progress(f'Overnight backtest through {day}: equity USD {nav:,.2f}')
    return portfolio

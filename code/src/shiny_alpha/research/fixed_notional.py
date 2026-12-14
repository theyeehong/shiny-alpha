"""Fixed-budget P&L after removing explicit external deposits/withdrawals."""
from collections import defaultdict
from datetime import date
import math


def fixed_performance(rows, initial_capital, budget, funding, *, per_position=False):
    if len(rows)<2 or initial_capital!=budget or budget<=0:
        raise ValueError('Fixed-notional metrics require a positive budget anchor and at least two sessions.')
    flows=defaultdict(float)
    deposits=withdrawals=0.0
    dates={row['date'] for row in rows}
    for item in funding:
        day=item['date']
        if isinstance(day,str):day=date.fromisoformat(day)
        amount=float(item['amount'])
        if day not in dates or not math.isfinite(amount):
            raise ValueError('Invalid external funding observation.')
        flows[day]+=amount
        deposits+=max(0,amount)
        withdrawals+=max(0,-amount)
    previous=float(initial_capital)
    cumulative=peak=0.0
    drawdown=0.0
    for row in rows:
        nav=float(row['equity'])
        pnl=nav-previous-flows[row['date']]
        if not math.isfinite(pnl) or nav<0:raise ValueError('Invalid fixed-budget cash/P&L.')
        cumulative+=pnl
        peak=max(peak,cumulative)
        drawdown=min(drawdown,cumulative-peak)
        previous=nav
    budget_metrics = ({"entry_budget_usd": float(budget), "ending_equity_usd": previous} if per_position
                      else {"daily_budget_usd": float(budget), "pnl_on_daily_budget": cumulative / budget,
                            "ending_trading_cash_usd": previous})
    return {'strategy_estimated_after_costs':{'total_return':None,'cagr':None,
            'annualized_volatility':None,'sharpe_risk_free_zero':None,'max_drawdown':None,'final_equity':previous},
        'benchmark_gross_total_return':{},
        'fixed_notional':{**budget_metrics, 'net_pnl_usd':cumulative, 'max_pnl_drawdown_usd':drawdown,
            'external_deposits_usd':deposits,'external_withdrawals_usd':withdrawals,
            'initial_funding_usd':float(initial_capital)},
        'sessions':len(rows),'start':rows[0]['date'].isoformat(),'end':rows[-1]['date'].isoformat()}


def pnl_points(data):
    """Net P&L in USD; no compounding or external cash flows in the curve."""
    fixed=data.manifest['configuration'].get('sizing_mode')=='fixed_notional'
    flows=defaultdict(float)
    for item in getattr(data,'funding',[]) or []:flows[item['date']]+=float(item['amount'])
    previous=float(data.manifest['configuration']['initial_capital'])
    cumulative=0.0
    result=[]
    for row in data.equity:
        value=float(row['equity'])
        daily=value-previous-(flows[row['date']] if fixed else 0)
        cumulative+=daily
        result.append({'date':row['date'],'daily_pnl':daily,'cumulative_pnl':cumulative,
            'external_flow':flows[row['date']] if fixed else 0})
        previous=value
    return result

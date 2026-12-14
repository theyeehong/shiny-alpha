"""Scoped ETF checks; unrelated equity anomalies do not certify or block ETFs."""
from shiny_alpha.data.ingestion import utc_now
from shiny_alpha.backtest.models import BacktestDataError


def inspect_funds(market):
    report={'schema_version':1,'created_at':utc_now(),'status':'complete','warnings':[],
        'scope':'Explicit funds basket and benchmark sessions only. No stock universe price or metadata substitution.',
        'start':market.dates[0].isoformat(),'end':market.dates[-1].isoformat(),'benchmark_sessions':len(market.dates),'funds':[]}
    if (market.dates[0]-market.config.start).days>7 or (market.config.end-market.dates[-1]).days>7:
        raise BacktestDataError('Benchmark history truncates the requested overnight interval by more than seven days.')
    for ticker in market.config.tickers:
        for day in market.dates:
            bar=market.bars(day,[ticker]).get(ticker)
            if bar is None:
                raise BacktestDataError(f'Missing fund bar for {ticker} on benchmark session {day}.')
            bar.raw_open
            bar.raw_close
        report['funds'].append({'ticker':ticker,'security_id':market.security_id(ticker),'observations':len(market.dates)})
    report['warnings'].append('Idealized closing-price sizing and daily auction-price fills; no intraday order-book or broker execution validation.')
    report['warnings'].append('Same-day sale proceeds are reused; no settlement restrictions. Dividend cash uses the existing ex-date-close convention.')
    report['status']='complete_with_warnings'
    return report

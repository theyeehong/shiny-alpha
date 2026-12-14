"""Explicit-basket overnight signals, independent of allocation and execution."""
import math
from statistics import stdev
from shiny_alpha.signals.base import Candidate
from shiny_alpha.backtest.models import BacktestDataError


class OvernightSignal:
    def __init__(self,config):
        self.config=config

    def allows_entry(self, bar):
        return True

    def candidates(self,market,asof):
        quotes=market.bars(asof,self.config.tickers)
        result=[]
        for ticker in self.config.tickers:
            if ticker not in quotes:
                raise BacktestDataError(f'Missing required closing price for {ticker} on {asof}.')
            bar = quotes[ticker]
            if not self.allows_entry(bar):
                continue
            volatility=None
            if self.config.allocation=='inverse_volatility':
                cutoff=market.previous_session(asof)
                rows=market.adjusted_closes_window(cutoff,[ticker],self.config.volatility_sessions)
                prices=[row['closeadj'] for row in rows]
                if len(prices)!=self.config.volatility_sessions+1 or any(p is None or not math.isfinite(p) or p<=0 for p in prices):
                    raise BacktestDataError('Inverse-volatility overnight allocation requires a complete prior-session risk window; start later or use equal_weight.')
                volatility=stdev(math.log(b/a) for a,b in zip(prices,prices[1:]))*math.sqrt(252)
            result.append(Candidate(ticker,market.security_id(ticker),0,float(bar.raw_close),volatility,None))
        return result


class DownDayOvernightSignal(OvernightSignal):
    def allows_entry(self, bar):
        # Sharadar open and close use the same split-adjusted units. Compare
        # directly so equal quotes remain flat, including on split sessions.
        if any(price is None or not math.isfinite(price) or price <= 0
               for price in (bar.open, bar.close)):
            raise BacktestDataError(
                f"Invalid intraday open/close for {bar.ticker} on {bar.date}."
            )
        return bar.close < bar.open

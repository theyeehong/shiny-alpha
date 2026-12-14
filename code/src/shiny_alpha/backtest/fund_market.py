"""ETF basket adapter with run-local caches for prices and source actions."""
from bisect import bisect_left, bisect_right
from datetime import timedelta
from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.backtest.models import Bar,BacktestDataError
from shiny_alpha.execution.action_reviews import load_action_reviews
from shiny_alpha.execution.settlement_reviews import load_settlement_reviews
from shiny_alpha.execution.fx import FXBook


class FundMarket(CatalogMarket):
    price_table='funds'

    def __init__(self,catalog,config):
        self.catalog,self.connection,self.config=catalog,catalog.connection,config
        for table,required in {'funds':{'ticker','date','open','close','closeadj','closeunadj','volume'},
                               'tickers':{'ticker','permaticker','table'},
                               'actions':{'ticker','date','action','value','contraticker'}}.items():
            if not required<=set(catalog.types.get(table,{})):
                raise BacktestDataError(f'Missing {table} fields for ETF overnight research.')
        names=sorted(set(config.tickers)|{config.benchmark})
        marks=','.join('?' for _ in names)
        rows=self.connection.execute(f'SELECT ticker,MIN(permaticker),COUNT(DISTINCT permaticker) FROM tickers '
            f'WHERE lower(trim("table")) IN (\'sfp\',\'funds\') AND ticker IN ({marks}) GROUP BY ticker',names).fetchall()
        if {row[0] for row in rows}!=set(names) or any(count!=1 or not identity for _,identity,count in rows):
            raise BacktestDataError('Explicit fund/benchmark tickers need unique SFP permanent identities.')
        self.securities={ticker:identity for ticker,identity,_ in rows}
        if len({self.securities[ticker] for ticker in config.tickers})!=len(config.tickers):
            raise BacktestDataError('Explicit basket labels must represent distinct permanent fund identities.')
        self.source_security_ids=dict(self.securities)
        self._execution_tickers={ticker:ticker for ticker in names}
        self.connection.execute('CREATE TEMP TABLE bt_metadata(ticker VARCHAR,metadata_ticker VARCHAR,security_id VARCHAR)')
        self.connection.executemany('INSERT INTO bt_metadata VALUES(?,?,?)',[(ticker,ticker,identity) for ticker,identity in self.securities.items()])
        self.benchmark={}
        for row in self.connection.execute('SELECT ticker,date,open,close,closeadj,closeunadj,volume FROM funds WHERE ticker=? AND date<=? ORDER BY date',
                [config.benchmark,config.end+timedelta(days=45)]).fetchall():
            bar=Bar(*row)
            if bar.date in self.benchmark:
                raise BacktestDataError('Duplicate benchmark session.')
            self.benchmark[bar.date]=bar
        self.sessions=sorted(self.benchmark)
        self.dates=[day for day in self.sessions if config.start<=day<=config.end]
        if len(self.dates)<2:
            raise BacktestDataError('Overnight research needs at least two in-period benchmark sessions.')
        self.connection.execute('CREATE TEMP TABLE bt_calendar(date DATE PRIMARY KEY)')
        self.connection.execute(
            'INSERT INTO bt_calendar SELECT unnest(?::DATE[])', [self.sessions]
        )
        self._month,self._cached_tickers,self._bars=None,set(),{}
        paths=getattr(catalog,'paths',None)
        self.action_review_path=paths.code/'configs/data/action_reviews.toml' if paths else None
        self.action_reviews=load_action_reviews(self.action_review_path) if self.action_review_path else []
        self.settlement_review_path=paths.code/'configs/data/settlement_reviews.toml' if paths else None
        self.settlement_reviews=load_settlement_reviews(self.settlement_review_path)
        self.fx_path=paths.data/'reference/fx_usd.csv' if paths else None
        self.fx=FXBook.load(self.fx_path)

        self._fund_names = set(names)
        first_index = bisect_left(self.sessions, self.dates[0])
        self._prices_from = self.sessions[max(0, first_index - config.volatility_sessions - 1)]
        self._prices_through = self.dates[-1]
        self._fund_bars = {}
        rows = self.connection.execute(
            f'SELECT ticker,date,open,close,closeadj,closeunadj,volume FROM funds '
            f'WHERE date BETWEEN ? AND ? AND ticker IN ({marks})',
            [self._prices_from, self._prices_through, *names],
        ).fetchall()
        for row in rows:
            bar = Bar(*row)
            key = (bar.date, bar.ticker)
            if key in self._fund_bars:
                raise BacktestDataError(f'Duplicate fund bar for {bar.ticker} on {bar.date}.')
            self._fund_bars[key] = bar

        # Cache raw records only. The shared action engine still applies
        # identity, review and entitlement checks within each requested window.
        self._actions_after = self.dates[0] - timedelta(days=1)
        self._actions_through = self.dates[-1]
        self._fund_action_rows = super()._source_action_rows(
            self._actions_after, self._actions_through, names
        )
        self._fund_action_dates = [row[1] for row in self._fund_action_rows]

    def bars(self, day, tickers):
        if not self._prices_from <= day <= self._prices_through:
            return super().bars(day, tickers)
        names = set(tickers)
        result = super().bars(day, names - self._fund_names)
        result.update({ticker: self._fund_bars[day, ticker]
                       for ticker in names if (day, ticker) in self._fund_bars})
        return result

    def _source_action_rows(self, after, through, tickers):
        if self._actions_after <= after <= through <= self._actions_through:
            left = bisect_right(self._fund_action_dates, after)
            right = bisect_right(self._fund_action_dates, through)
            names = set(tickers)
            return [row for row in self._fund_action_rows[left:right] if row[0] in names]
        return super()._source_action_rows(after, through, tickers)

    def adjusted_closes_window(self,asof,tickers,sessions):
        first,last=self._bounds(asof,sessions)
        if not tickers:
            return []
        names = sorted(set(tickers))
        if (self._prices_from <= first <= last <= self._prices_through
                and self._fund_names.issuperset(names)):
            dates = self.sessions[bisect_left(self.sessions, first):bisect_right(self.sessions, last)]
            return [
                {'ticker': ticker, 'date': day, 'closeadj': self._fund_bars[day, ticker].closeadj}
                for ticker in names for day in dates if (day, ticker) in self._fund_bars
            ]
        marks=','.join('?' for _ in tickers)
        rows=self.connection.execute('SELECT ticker,date,closeadj FROM funds JOIN bt_calendar USING(date) WHERE date BETWEEN ? AND ? AND ticker IN ('+marks+') ORDER BY ticker,date',
            [first,last,*tickers]).fetchall()
        return [{'ticker':ticker,'date':day,'closeadj':close} for ticker,day,close in rows]

    def returns_window(self,asof,tickers,sessions):
        previous,result={},[]
        for row in self.adjusted_closes_window(asof,tickers,sessions):
            ticker,price=row['ticker'],row['closeadj']
            prior=previous.get(ticker)
            if prior is not None and price is not None and prior>0 and price>0:
                result.append({'ticker':ticker,'date':row['date'],'return':price/prior-1})
            previous[ticker]=price
        return result

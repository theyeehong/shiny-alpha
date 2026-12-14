"""Independent arithmetic for close/open fills, entitlements and saved replay."""
from datetime import date
from decimal import Decimal
from dataclasses import replace
from pathlib import Path
import csv
import json
import tempfile
import unittest
from unittest.mock import patch
from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.models import Bar,Action,BacktestDataError
from shiny_alpha.backtest.overnight import simulate_overnight
from shiny_alpha.execution.fees.base import FeeQuote
from shiny_alpha.execution.orders import affordable_shares
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.reporting.backtest import ResultWriter
from shiny_alpha.research.accounting import reconcile_ledgers
from shiny_alpha.signals.overnight import OvernightSignal
from tests.fixtures.backtest_market import MemoryMarket,ZeroFees


class FlatFee:
    def quote(self,side,quantity,price):
        return FeeQuote({'platform':Decimal(1)})


class OvernightTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='overnight tests ')
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.market=MemoryMarket()
        self.config=BacktestConfig(start=self.market.dates[0],end=self.market.dates[-1],strategy='overnight',universe='funds',
            tickers=('AAA',),rebalance='daily',holdings=1,max_weight=1,cash_reserve=0,slippage_bps=0)

    def run_case(self,fees=None):
        writer=ResultWriter(self.folder)
        (self.folder/'manifest.json').write_text(json.dumps({'execution_model':'close_to_open'}))
        try:
            portfolio=simulate_overnight(self.market,self.config,OvernightSignal(self.config),EqualWeight(1),fees or ZeroFees(),[],writer.emit,
                source_dividend_basis='split_adjusted')
        finally:
            writer.close()
        report=json.loads(reconcile_ledgers(self.folder,5000).read_text())
        self.assertEqual(report['status'],'passed',report)
        with (self.folder/'orders.csv').open() as stream:
            orders=list(csv.DictReader(stream))
        return portfolio,writer.equity,orders

    def test_flat_prices_every_overnight_weekend_gap_and_no_unpaired_final_buy(self):
        portfolio,rows,orders=self.run_case()
        self.assertEqual([r['equity'] for r in rows],[5000]*4)
        self.assertFalse(portfolio.positions)
        self.assertEqual([(r['side'],r['execution_session']) for r in orders],[('buy','close'),('sell','open')]*3)
        self.assertEqual(orders[2]['date'],'2020-01-03')
        self.assertEqual(orders[3]['date'],'2020-01-06')
        self.assertEqual(orders[-1]['date'],'2020-01-07')
        from shiny_alpha.strategies.registry import STRATEGIES
        with patch.dict(STRATEGIES,{'another_overnight_rule':STRATEGIES['overnight']}):
            self.config=replace(self.config,strategy='another_overnight_rule')
            _,reused,_=self.run_case()
            self.assertEqual([r['equity'] for r in reused],[5000]*4)

    def test_only_overnight_moves_compound_and_intraday_moves_do_not(self):
        for day,op,cl in zip(self.market.dates,(50,110,180,100),(100,200,100,300)):
            self.market.prices[(day,'AAA')]=Bar('AAA',day,op,cl,cl,cl,1000000)
        portfolio,rows,_=self.run_case()
        self.assertEqual([r['equity'] for r in rows],[5000,5500,4960,4960])
        self.assertEqual(portfolio.cash,4960)

    def test_fee_inclusive_maximum_whole_share_sizing(self):
        self.assertEqual(affordable_shares(Decimal(5000),Decimal(100),FlatFee(),0),49)
        _,rows,_=self.run_case(FlatFee())
        self.assertEqual([r['equity'] for r in rows],[4999,4997,4995,4994])

    def test_split_adjusts_entering_shares_before_opening_sale(self):
        changed=self.market.dates[1]
        for day in self.market.sessions:
            self.market.prices[(day,'AAA')]=Bar('AAA',day,50,50,50,100 if day<changed else 50,1000000)
        self.market.events=[Action('AAA',changed,'split',2)]
        _,rows,orders=self.run_case()
        self.assertEqual([r['equity'] for r in rows],[5000]*4)
        self.assertEqual(Decimal(orders[1]['quantity']),100)

    def test_dividend_belongs_to_entering_holders_not_ex_date_close_buyers(self):
        ex=self.market.dates[1]
        for day in self.market.sessions:
            price=100 if day<ex else 99
            self.market.prices[(day,'AAA')]=Bar('AAA',day,price,price,99,price,1000000)
        self.market.events=[Action('AAA',ex,'dividend',1)]
        _,rows,orders=self.run_case()
        self.assertEqual(rows[1]['equity'],Decimal(4985))
        self.assertEqual(rows[-1]['equity'],Decimal(4985))
        with (self.folder/'actions.csv').open() as stream:
            dividends=[r for r in csv.DictReader(stream) if r['action']=='cash_dividend_ex_date_close']
        self.assertEqual(Decimal(dividends[0]['quantity']),50)
        self.assertEqual(Decimal(dividends[0]['gross_dividend']),50)

    def test_buying_ex_date_close_creates_no_new_dividend_entitlement(self):
        self.market.events=[Action('AAA',self.market.dates[0],'dividend',10)]
        _,rows,_=self.run_case()
        self.assertEqual(rows[-1]['equity'],5000)

    def test_missing_held_opening_quote_stops_instead_of_delaying_exit(self):
        self.market.prices.pop((self.market.dates[1],'AAA'))
        with self.assertRaisesRegex(BacktestDataError,'Missing overnight'):
            self.run_case()

    def test_replay_rejects_reordered_phases_or_undeclared_same_close_sizing(self):
        self.run_case()
        path=self.folder/'orders.csv'
        with path.open() as stream:
            reader=csv.DictReader(stream)
            fields=reader.fieldnames
            rows=list(reader)
        rows[0]['sizing_assumption']=''
        with path.open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=fields)
            writer.writeheader();writer.writerows(rows)
        audit=json.loads(reconcile_ledgers(self.folder,5000).read_text())
        self.assertEqual(audit['status'],'failed')


if __name__=='__main__':
    unittest.main()

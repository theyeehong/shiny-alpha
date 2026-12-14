"""Listing-unit economics and qualified consideration must never be guessed."""
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.backtest.models import Action, Bar, Portfolio, BacktestDataError
from shiny_alpha.execution.corporate_actions import before_open
from shiny_alpha.execution.action_reviews import load_action_reviews
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from tests.fixtures.backtest_market import MemoryMarket, FixedSignal, MemoryRecorder, ZeroFees


class ActionExpansionTests(unittest.TestCase):
    def test_adr_sharefactor_metadata_does_not_reduce_amam_listing_units(self):
        market, records = MemoryMarket(), MemoryRecorder()
        market.events=[Action('AAA',market.dates[1],'adrratiosplit',.1428571)]
        config=BacktestConfig(start=market.dates[0],end=market.dates[-1],holdings=1,max_weight=1,cash_reserve=0,slippage_bps=0)
        portfolio=simulate(market,config,FixedSignal(),EqualWeight(1),ZeroFees(),[],records.emit)
        self.assertEqual(portfolio.positions,{'AAA':Decimal(50)})
        self.assertEqual(records.rows['equity'][-1]['equity'],5000)
        self.assertEqual([r['action'] for r in records.rows['actions']],['adrratiosplit'])

    def test_adr_metadata_does_not_explain_an_actual_unrecorded_listing_split(self):
        market, records = MemoryMarket(), MemoryRecorder()
        changed=market.dates[1]
        for day in market.sessions:
            market.prices[(day,'AAA')]=Bar('AAA',day,50,50,50,100 if day<changed else 50,1000000)
        market.events=[Action('AAA',changed,'adrratiosplit',2)]
        config=BacktestConfig(start=market.dates[0],end=market.dates[-1],holdings=1,max_weight=1,cash_reserve=0,slippage_bps=0)
        with self.assertRaisesRegex(BacktestDataError,'Unexplained split'):
            simulate(market,config,FixedSignal(),EqualWeight(1),ZeroFees(),[],records.emit)

    def test_exact_usd_and_security_legs_are_additive_in_their_own_units(self):
        portfolio=Portfolio(Decimal(0),{'AAA':Decimal(3)})
        events=[Action('AAA',date(2020,1,2),'acquisitioncashusd',10),
                Action('AAA',date(2020,1,2),'acquisitioncommon',2,'ACQ'),
                Action('AAA',date(2020,1,2),'acquisitionpreferred',.5,'PREF'),
                Action('AAA',date(2020,1,2),'acquisitionwarrant',.25,'WARRANT')]
        before_open(portfolio,None,events,date(2020,1,3),lambda *args:None)
        self.assertEqual(portfolio.cash,30)
        self.assertEqual(portfolio.positions,{'ACQ':Decimal(6),'PREF':Decimal('1.5'),'WARRANT':Decimal('.75')})

    def test_identical_legacy_and_native_cash_are_not_paid_twice(self):
        portfolio=Portfolio(Decimal(0),{'AAA':Decimal(3)})
        events=[Action('AAA',date(2020,1,2),kind,10) for kind in ('acquisitioncash','acquisitioncashusd')]
        before_open(portfolio,None,events,date(2020,1,3),lambda *args:None)
        self.assertEqual(portfolio.cash,30)
        self.assertFalse(portfolio.positions)

    def test_conflicting_legacy_and_native_legs_fail_before_cash_is_invented(self):
        portfolio=Portfolio(Decimal(0),{'AAA':Decimal(3)})
        with self.assertRaisesRegex(BacktestDataError,'Overlapping'):
            before_open(portfolio,None,[Action('AAA',date(2020,1,2),'acquisitioncash',10),
                Action('AAA',date(2020,1,2),'acquisitioncashusd',11)],date(2020,1,3),lambda *args:None)
        self.assertEqual(portfolio.cash,0)
        self.assertEqual(portfolio.positions,{'AAA':Decimal(3)})

    def test_foreign_currency_estimates_elections_and_unmapped_receipts_remain_strict(self):
        for kind in ('acquisitioncashcad','acquisitionestimatedcashusd','acquisitionelectcashusd'):
            with self.subTest(kind=kind),self.assertRaises(BacktestDataError):
                before_open(Portfolio(Decimal(0),{'AAA':Decimal(3)}),None,
                    [Action('AAA',date(2020,1,2),kind,10)],date(2020,1,3),lambda *args:None)
        with self.assertRaisesRegex(BacktestDataError,'counterparty'):
            before_open(Portfolio(Decimal(0),{'AAA':Decimal(3)}),None,
                [Action('AAA',date(2020,1,2),'acquisitioncommon',2)],date(2020,1,3),lambda *args:None)

    def test_bankruptcy_market_cap_is_never_used_as_per_share_cash(self):
        portfolio=Portfolio(Decimal(0),{'AAA':Decimal(3)})
        with self.assertRaisesRegex(BacktestDataError,'Unresolved delisting'):
            before_open(portfolio,None,[Action('AAA',date(2020,1,2),'bankruptcyliquidation',6.3)],
                        date(2020,1,3),lambda *args:None)
        self.assertEqual(portfolio.cash,0)

    def test_exact_receipts_settle_after_last_trade_and_require_a_real_receiving_price(self):
        for receiving_price in (True,False):
            with self.subTest(receiving_price=receiving_price):
                market,records=MemoryMarket(),MemoryRecorder()
                last_trade=market.dates[1]
                market.events=[Action('AAA',last_trade,'acquisitioncashusd',10),
                               Action('AAA',last_trade,'acquisitioncommon',.5,'ACQ')]
                if receiving_price:
                    market.prices.update({(day,'ACQ'):Bar('ACQ',day,200,200,200,200,1000000) for day in market.sessions})
                config=BacktestConfig(start=market.dates[0],end=market.dates[-1],holdings=1,max_weight=1,cash_reserve=0,slippage_bps=0)
                if not receiving_price:
                    with self.assertRaises(BacktestDataError):
                        simulate(market,config,FixedSignal(),EqualWeight(1),ZeroFees(),[],records.emit)
                    continue
                simulate(market,config,FixedSignal(),EqualWeight(1),ZeroFees(),[],records.emit)
                self.assertEqual([row['equity'] for row in records.rows['equity']],[5000,5000,5500,5500])
                self.assertEqual({row['date'] for row in records.rows['actions']},{market.dates[2]})

    def test_review_loader_requires_identity_positive_ratio_and_sourced_unique_events(self):
        header='version=1\nprovider="sharadar_direct"\n'
        event=('\n[[missing_splits]]\nsecurity_id="123"\nticker="SYNTHETIC"\ndate=2020-01-03\n'
               'ratio=2.0\nreason="Synthetic test"\nevidence=["https://example.test/review"]\n')
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/'reviews.toml'
            file.write_text(header+event)
            review=load_action_reviews(file)[0]
            self.assertEqual((review.security_id,review.date,review.ratio),('123',date(2020,1,3),2))
            for invalid in (event+event,event.replace('ratio=2.0','ratio=-2.0'),
                            event.replace('security_id="123"','security_id=""'),event.replace('https://','http://')):
                file.write_text(header+invalid)
                with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                    load_action_reviews(file)


if __name__=='__main__':
    unittest.main()

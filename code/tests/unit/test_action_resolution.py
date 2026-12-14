"""Hand-calculated payouts, dates, FX and complete-package conflict checks."""
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.backtest.models import Action,Bar,Portfolio,BacktestDataError
from shiny_alpha.execution.corporate_actions import before_open,opening_source_events
from shiny_alpha.execution.fx import FXBook,FXRate
from shiny_alpha.execution.otc_notices import OtcNotice
from shiny_alpha.execution.settlement_reviews import SettlementReview,apply_settlement_reviews,load_settlement_reviews
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.reporting.backtest import ResultWriter
from shiny_alpha.research.accounting import reconcile_ledgers
from shiny_alpha.research.action_requirements import _merger_exit_session, requirement
from tests.fixtures.backtest_market import MemoryMarket,FixedSignal,MemoryRecorder,ZeroFees
import json


class ActionResolutionTests(unittest.TestCase):
    def test_merger_notice_coverage_requires_a_usable_open_before_the_event(self):
        market = MemoryMarket()
        published, available_open, last_session, following_session = market.dates
        notice = OtcNotice("001", published, last_session, "https://example.com/notice",
                           "https://example.com/suspension", "merger_election")
        self.assertEqual(_merger_exit_session(market, "AAA", last_session, notice), available_open)
        key = available_open, "AAA"
        market.prices[key] = replace(market.prices[key], volume=0)
        self.assertIsNone(_merger_exit_session(market, "AAA", last_session, notice))
        self.assertEqual(_merger_exit_session(market, "AAA", following_session, notice), last_session)

    def run_market(self,market):
        config=BacktestConfig(start=market.dates[0],end=market.dates[-1],holdings=1,max_weight=1,cash_reserve=0,slippage_bps=0)
        with tempfile.TemporaryDirectory() as folder:
            writer=ResultWriter(Path(folder))
            try:
                portfolio=simulate(market,config,FixedSignal(),EqualWeight(1),ZeroFees(),[],writer.emit)
            finally:
                writer.close()
            audit=json.loads(reconcile_ledgers(Path(folder),5000).read_text())
            self.assertEqual(audit['status'],'passed',audit)
            return portfolio,[row['equity'] for row in writer.equity]

    def test_spac_common_metadata_preserves_shares_and_reconciles(self):
        market=MemoryMarket()
        market.events=[Action('AAA',market.dates[1],kind,contraticker='PRIOR.UNIT') for kind in ('spacmerger','spacunitseparation')]
        portfolio,equity=self.run_market(market)
        self.assertEqual(portfolio.positions,{'AAA':Decimal(50)})
        self.assertEqual(equity,[5000]*4)

    def test_verified_legal_cancellation_writes_off_equity_without_a_quote_or_fictitious_cash(self):
        market=MemoryMarket()
        cancelled=market.dates[1]
        market.events=[Action('AAA',cancelled,'equitycancellation',1)]
        market.prices={key:value for key,value in market.prices.items() if key[0]<cancelled}
        portfolio,equity=self.run_market(market)
        self.assertFalse(portfolio.positions)
        self.assertEqual(portfolio.cash,0)
        self.assertEqual(equity,[5000,0,0,0])

    def test_cancellation_does_not_hide_other_incomplete_economics(self):
        portfolio=Portfolio(Decimal(0),{'AAA':Decimal(50)})
        events=[Action('AAA',date(2020,1,3),'equitycancellation',1),Action('AAA',date(2020,1,3),'acquisitionbesteffortcashusd',5)]
        with self.assertRaises(BacktestDataError):
            before_open(portfolio,None,events,date(2020,1,3),lambda *args:None)
        self.assertEqual(portfolio.positions['AAA'],50)

    def test_explicit_researched_outcome_override_retains_precedence(self):
        portfolio=Portfolio(Decimal(0),{'AAA':Decimal(50)})
        events=[Action('AAA',date(2020,1,3),'equitycancellation',1),
                Action('AAA',date(2020,1,3),'manual_cash_exit',10,reason='Synthetic superseding court outcome')]
        before_open(portfolio,None,events,date(2020,1,3),lambda *args:None)
        self.assertEqual(portfolio.cash,500)
        self.assertFalse(portfolio.positions)

    def review(self):
        day=date(2020,1,3)
        source=(Action('',day,'acquisitionelectcashusd',10,'ACQ'),Action('',day,'acquisitionelectcommon',.4,'ACQ'))
        return SettlementReview('001',day,source,(Action('',day,'acquisitionstock',.4,'ACQ'),),'Synthetic non-election final allocation',('https://example.test/final',))

    def test_reviewed_final_default_is_not_offer_sum_and_uses_effective_date(self):
        market=MemoryMarket()
        review=self.review()
        market.events=[replace(item,ticker='AAA') for item in review.source_legs]
        market.prices.update({(day,'ACQ'):Bar('ACQ',day,200,200,200,200,1000000) for day in market.sessions})
        original=market.actions
        market.actions=lambda after,through,tickers:apply_settlement_reviews(original(after,through,tickers),[review],after,through,{t:market.security_id(t) for t in tickers})
        portfolio,equity=self.run_market(market)
        self.assertEqual(equity,[5000,4000,4000,4000])
        self.assertEqual(portfolio.positions,{'ACQ':Decimal(20)})
        self.assertEqual(portfolio.cash,0)

    def test_review_mismatch_missing_extra_or_wrong_identity_never_changes_receipts(self):
        review=self.review()
        source=[replace(item,ticker='AAA') for item in review.source_legs]
        for invalid in (source[:1],[replace(source[0],value=11),source[1]],source+[Action('AAA',review.date,'acquisitioncashusd',1)]):
            with self.subTest(invalid=invalid),self.assertRaises(BacktestDataError):
                apply_settlement_reviews(invalid,[review],date(2020,1,2),review.date,{'AAA':'001'})
        self.assertEqual(apply_settlement_reviews(source,[review],date(2020,1,2),review.date,{'AAA':'OTHER'}),source)

    def test_shipped_final_allocations_are_validated_complete_packages(self):
        path=Path(__file__).resolve().parents[2]/'configs/data/settlement_reviews.toml'
        reviews = {review.security_id: review for review in load_settlement_reviews(path)}
        for security_id in ("194984", "119498"):
            with self.subTest(security_id=security_id):
                review = reviews[security_id]
                self.assertEqual((review.sequence, review.timing), ("terminal", "effective"))
                receipt, = review.receipts
                self.assertEqual((receipt.action, receipt.value, receipt.contraticker),
                                 ("acquisitionstock", .4517, "DIS"))

    def test_metadata_only_review_delivers_successor_after_the_last_session(self):
        path = Path(__file__).resolve().parents[2] / "configs/data/settlement_reviews.toml"
        shipped = next(item for item in load_settlement_reviews(path) if item.security_id == "633435")
        self.assertEqual(shipped.date, date(2018, 3, 9))
        self.assertEqual(shipped.receipts[0].contraticker, "GLIBA1")
        market = MemoryMarket()
        last_trade = market.dates[1]
        first_successor = market.dates[2]
        markers = tuple(replace(item, date=last_trade) for item in shipped.source_markers)
        receipt = replace(shipped.receipts[0], date=last_trade, contraticker="ACQ")
        review = replace(shipped, security_id="001", date=last_trade,
                         source_markers=markers, receipts=(receipt,))
        market.events = [replace(item, ticker="AAA") for item in markers]
        market.prices = {key: value for key, value in market.prices.items() if key[0] <= last_trade}
        market.prices.update({(day, "ACQ"): Bar("ACQ", day, 110, 110, 110, 110, 1_000_000)
                              for day in market.sessions if day >= first_successor})
        original = market.actions
        market.actions = lambda after, through, tickers: apply_settlement_reviews(
            original(after, through, tickers), [review], after, through,
            {ticker: market.security_id(ticker) for ticker in tickers},
        )
        portfolio, equity = self.run_market(market)
        self.assertEqual(equity, [5000, 5000, 5500, 5500])
        self.assertEqual(portfolio.positions, {"ACQ": Decimal(50)})
        self.assertEqual(portfolio.cash, 0)
        source = market.events
        for changed in (source[1:], [*source, Action("AAA", last_trade, "acquisitioncash", 1)]):
            with self.subTest(changed=changed), self.assertRaisesRegex(BacktestDataError, "conflicts"):
                apply_settlement_reviews(changed, [review], market.dates[0], first_successor, {"AAA": "001"})

    def test_foreign_cash_conversion_is_past_only_and_after_last_trade(self):
        market=MemoryMarket()
        market.events=[Action('AAA',market.dates[0],'acquisitioncashcad',10)]
        market.fx=FXBook([FXRate(market.dates[0],'CAD',Decimal('.75'),'https://example.test/rate')])
        portfolio,equity=self.run_market(market)
        self.assertEqual(equity,[5000,375,375,375])
        self.assertEqual(portfolio.cash,375)

    def test_future_and_stale_fx_are_rejected_and_ineligible_events_do_not_require_fx(self):
        for rate_day in (date(2020,1,3),date(2019,12,24)):
            book=FXBook([FXRate(rate_day,'CAD',Decimal('.75'),'https://example.test/rate')])
            with self.assertRaisesRegex(BacktestDataError,'Missing historical'):
                book.resolve([Action('AAA',date(2020,1,2),'acquisitioncashcad',10)])
        late=FXBook([FXRate(date(2020,1,2),'CAD',Decimal('.75'),'https://example.test/rate',date(2020,1,6))])
        with self.assertRaisesRegex(BacktestDataError,'Missing historical'):
            late.rate('CAD',date(2020,1,2))
        market=MemoryMarket()
        market.fx=FXBook()
        market.events=[Action('AAA',market.dates[0],'acquisitioncashcad',10)]
        self.assertEqual(opening_source_events(market,market.sessions[0],market.dates[0],{'AAA'})[0],[])

    def test_usd_foreign_overlap_stops_instead_of_double_paying(self):
        day=date(2020,1,2)
        book=FXBook([FXRate(day,'CAD',Decimal('.75'),'https://example.test/rate')])
        with self.assertRaisesRegex(BacktestDataError,'Overlapping'):
            book.resolve([Action('AAA',day,'acquisitioncash',7.5),Action('AAA',day,'acquisitioncashcad',10)])

    def test_complete_default_cash_excludes_alternative_common_and_warrants(self):
        day=date(2020,1,2)
        book=FXBook([FXRate(day,'EUR',Decimal('1.1'),'https://example.test/rate')])
        package=[Action('AAA',day,'acquisitiondefaultcasheur',9),Action('AAA',day,'acquisitionalternativecommon',.5,'ACQ'),Action('AAA',day,'acquisitionalternativewarrant',.2)]
        final=book.resolve(package)
        self.assertEqual([(a.action,a.value) for a in final],[('acquisitioncash',9.9)])
        with self.assertRaisesRegex(BacktestDataError,'Incomplete'):
            book.resolve(package[:2])

    def test_fx_reference_validation_rejects_duplicates_and_invalid_units(self):
        rate=FXRate(date(2020,1,2),'CAD',Decimal('.75'),'https://example.test/rate')
        for rates in ([rate,rate],[replace(rate,usd_per_unit=Decimal(0))],[replace(rate,currency='UNKNOWN')]):
            with self.assertRaises(ValueError):
                FXBook(rates)

    def test_incomplete_and_offered_terms_are_not_labeled_as_exact_settlements(self):
        self.assertEqual(requirement('acquisitionbesteffortcashusd')[0],'incomplete_source')
        self.assertEqual(requirement('acquisitionelectstock')[0],'election_allocation')
        self.assertEqual(requirement('acquisitiondistributionstock')[0],'distribution_schedule')


if __name__=='__main__':
    unittest.main()

"""Independent fixed-dollar arithmetic, cash resets and funding replay."""
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import csv
import json
import tempfile
import unittest
from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.engine import simulate
from shiny_alpha.backtest.models import Bar
from shiny_alpha.backtest.overnight import simulate_overnight
from shiny_alpha.execution.fees.base import FeeQuote
from shiny_alpha.portfolio.construction.equal_weight import EqualWeight
from shiny_alpha.reporting.backtest import ResultWriter
from shiny_alpha.research.accounting import reconcile_ledgers
from shiny_alpha.research.fixed_notional import fixed_performance
from shiny_alpha.signals.base import Candidate
from shiny_alpha.signals.overnight import OvernightSignal
from tests.fixtures.backtest_market import MemoryMarket,ZeroFees


class OneDollarFee:
    def quote(self,side,quantity,price):return FeeQuote({'platform':Decimal(1)})


class TwoEntrySignal:
    def trade_intents(self, market, day, held):
        if day == market.dates[0]:
            return [], {"AAA": "indicator_exit"}
        candidates = [
            Candidate(ticker, market.security_id(ticker), 1, 100, .2, 1_000_000)
            for ticker in ("AAA", "ACQ") if ticker not in held
        ]
        return candidates, {}


class FixedEquityTests(unittest.TestCase):
    def test_concurrent_entries_keep_separate_budgets_and_replay_net_pnl(self):
        market = MemoryMarket()
        for day in market.sessions:
            market.prices[(day, "ACQ")] = Bar("ACQ", day, 50, 50, 50, 50, 1_000_000)
        sale_day, gap_day = market.dates[1:3]
        market.prices[(sale_day, "AAA")] = Bar("AAA", sale_day, 150, 150, 150, 150, 1_000_000)
        market.prices[(gap_day, "AAA")] = Bar("AAA", gap_day, 180, 100, 100, 100, 1_000_000)
        config = BacktestConfig(strategy="bollinger", rebalance="daily", sizing_mode="fixed_notional",
                                initial_capital=1000, entry_budget=1000, holdings=2,
                                cash_reserve=0, slippage_bps=0)
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / "manifest.json").write_text(json.dumps({
                "execution_model": "next_open", "configuration": config.to_dict()}))
            writer = ResultWriter(folder)
            try:
                final = simulate(market, config, TwoEntrySignal(), EqualWeight(.2),
                                 OneDollarFee(), [], writer.emit)
            finally:
                writer.close()
            audit = json.loads(reconcile_ledgers(folder, 1000).read_text())
            self.assertEqual(audit["status"], "passed", audit)
            with (folder / "orders.csv").open() as stream:
                orders = list(csv.DictReader(stream))
        self.assertEqual([(row["ticker"], row["quantity"]) for row in orders[:2]], [("AAA", "9"), ("ACQ", "19")])
        rejected, = [row for row in orders if row["status"] == "rejected"]
        self.assertEqual((rejected["date"], rejected["quantity"], rejected["reason"]),
                         (gap_day.isoformat(), "6", "entry_budget_exceeded_at_open"))
        self.assertEqual(final.positions, {"AAA": Decimal(9), "ACQ": Decimal(19)})
        self.assertEqual(final.cash, 99)
        self.assertEqual([row["amount"] for row in writer.funding], [1000, -497])
        result = fixed_performance(writer.equity, 1000, 1000, writer.funding, per_position=True)
        self.assertEqual(result["fixed_notional"]["ending_equity_usd"], 1949)
        self.assertEqual(result["fixed_notional"]["net_pnl_usd"], 446)
        self.assertIsNone(result["strategy_estimated_after_costs"]["cagr"])


class FixedNotionalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='fixed notional tests ')
        self.addCleanup(self.temp.cleanup)
        self.folder=Path(self.temp.name)
        self.market=MemoryMarket()
        self.config=BacktestConfig(start=self.market.dates[0],end=self.market.dates[-1],strategy='overnight',universe='funds',
            tickers=('AAA',),rebalance='daily',holdings=1,max_weight=1,cash_reserve=0,slippage_bps=0,
            initial_capital=1000,sizing_mode='fixed_notional',daily_budget=1000)
        for day,op,cl in zip(self.market.dates,(50,110,180,100),(100,200,100,300)):
            self.market.prices[day,'AAA']=Bar('AAA',day,op,cl,cl,cl,1000000)

    def run_case(self,fees=None):
        (self.folder/'manifest.json').write_text(json.dumps({'execution_model':'close_to_open','configuration':self.config.to_dict()}))
        writer=ResultWriter(self.folder)
        try:
            portfolio=simulate_overnight(self.market,self.config,OvernightSignal(self.config),EqualWeight(1),fees or ZeroFees(),[],writer.emit,source_dividend_basis='split_adjusted')
        finally:writer.close()
        audit=json.loads(reconcile_ledgers(self.folder,self.config.initial_capital).read_text())
        self.assertEqual(audit['status'],'passed',audit)
        with (self.folder/'orders.csv').open() as stream:orders=list(csv.DictReader(stream))
        metrics=fixed_performance(writer.equity,self.config.initial_capital,self.config.daily_budget,writer.funding)
        return portfolio,writer,orders,metrics

    def test_constant_budget_after_gain_and_loss_excludes_funding_from_profit(self):
        portfolio,writer,orders,metrics=self.run_case()
        self.assertEqual([Decimal(row['quantity']) for row in orders if row['side']=='buy'],[10,5,10])
        self.assertEqual([row['amount'] for row in writer.funding],[-100,100])
        self.assertEqual(portfolio.cash,1000)
        self.assertEqual(metrics['fixed_notional']['net_pnl_usd'],0)
        self.assertIsNone(metrics['strategy_estimated_after_costs']['cagr'])
        self.assertIsNone(metrics['strategy_estimated_after_costs']['total_return'])

    def test_whole_shares_and_spare_cash_fee_inclusive_budget(self):
        portfolio,writer,orders,metrics=self.run_case(OneDollarFee())
        buys=[row for row in orders if row['side']=='buy']
        self.assertEqual([Decimal(row['quantity']) for row in buys],[9,4,9])
        self.assertEqual([Decimal(row['cash_after']) for row in buys],[99,199,99])
        self.assertTrue(all(Decimal(row['notional'])+Decimal(row['fees'])<=1000 for row in buys))
        self.assertEqual([row['amount'] for row in writer.funding],[-88,82])
        self.assertEqual(metrics['fixed_notional']['net_pnl_usd'],4)
        self.assertEqual(portfolio.cash,998)

    def test_large_loss_does_not_stop_next_daily_budget(self):
        for day,op in zip(self.market.dates,(100,1,1,1)):
            self.market.prices[day,'AAA']=Bar('AAA',day,op,100,100,100,1000000)
        _,writer,orders,metrics=self.run_case()
        self.assertEqual([Decimal(row['quantity']) for row in orders if row['side']=='buy'],[10]*3)
        self.assertEqual(metrics['fixed_notional']['net_pnl_usd'],-2970)
        self.assertEqual(metrics['fixed_notional']['external_deposits_usd'],1980)
        self.assertEqual(metrics['fixed_notional']['ending_trading_cash_usd'],10)

    def test_cash_covers_exit_fee_even_when_sale_proceeds_are_smaller(self):
        self.config=replace(self.config,daily_budget=1001,initial_capital=1001)
        for day,op in zip(self.market.dates,(100,.001,.001,.001)):
            self.market.prices[day,'AAA']=Bar('AAA',day,op,100,100,100,1000000)
        _,writer,orders,metrics=self.run_case(OneDollarFee())
        self.assertTrue(any(row['session']=='open' for row in writer.funding))
        self.assertEqual(len([r for r in orders if r['side']=='sell']),3)
        self.assertAlmostEqual(metrics['fixed_notional']['net_pnl_usd'],3*(.01-1000-2))

    def test_price_above_budget_keeps_cash_without_fractional_or_invented_fills(self):
        self.config=replace(self.config,daily_budget=1,initial_capital=1)
        _,writer,orders,metrics=self.run_case()
        self.assertTrue(all(row['status']=='rejected' for row in orders))
        self.assertEqual(metrics['fixed_notional']['net_pnl_usd'],0)
        self.assertEqual(writer.funding,[])

    def test_changed_funding_breaks_independent_cash_replay(self):
        self.run_case()
        path=self.folder/'funding.csv'
        with path.open() as stream:
            reader=csv.DictReader(stream);fields=reader.fieldnames;rows=list(reader)
        rows[0]['amount']='-101'
        with path.open('w',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader();writer.writerows(rows)
        audit=json.loads(reconcile_ledgers(self.folder,1000).read_text())
        self.assertEqual(audit['status'],'failed')

    def test_budget_and_execution_model_are_validated(self):
        for changes in ({'daily_budget':0},{'daily_budget':float('nan')},{'initial_capital':5000},{'cash_reserve':.1},{'sizing_mode':'other'}):
            with self.assertRaises(ValueError):replace(self.config,**changes)

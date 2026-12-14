from dataclasses import replace
import csv
import io
import importlib.util
import json
import math
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile
from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.backtest.run import run_backtest
from shiny_alpha.backtest.fund_market import FundMarket
from shiny_alpha.data.normalization import normalize_snapshot
from shiny_alpha.data.storage.catalog import ResearchCatalog,build_catalog
from shiny_alpha.data.validation import audit_snapshot
from shiny_alpha.research.readiness import research_check
from shiny_alpha.reporting.analysis import load_backtest_report
from shiny_alpha.interfaces.cli import main
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import RUN_ID,replace_table


@unittest.skipUnless(importlib.util.find_spec('duckdb'),'Install .[research]')
class OvernightBacktestTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='overnight integration ')
        self.addCleanup(self.temp.cleanup)
        self.paths,_,_,_,base=prepare_backtest(Path(self.temp.name)/'project')
        raw=self.paths.raw/'sharadar/snapshots'/RUN_ID
        def read(table):
            with ZipFile(raw/f'{table}.csv.zip') as archive:
                content=archive.read(next(n for n in archive.namelist() if n.endswith('.csv'))).decode('utf-8-sig')
            rows=list(csv.reader(io.StringIO(content)))
            return rows[0],rows[1:]
        header,rows=read('funds')
        clones=[]
        for i,row in enumerate(rows):
            for ticker,price in (('SOXL',20+i*.02+math.sin(i/7)*.1),('SOXX',60+i*.015+math.sin(i/5)*.2)):
                opening = price + (i % 3 - 1) * .05 if ticker == 'SOXL' else price
                clones.append([ticker,row[1],opening,price+.1,price-.1,price,1000000,price,price,'2020-07-01'])
        replace_table(raw,'funds',header,rows+clones)
        header,rows=read('tickers')
        for ticker,identity in (('SOXL','117993'),('SOXX','ETF2'),('SPY','ETF3')):
            rows.append(['SFP',identity,ticker,'N','2018-01-01','2020-06-30','ETF'])
        replace_table(raw,'tickers',header,rows)
        self.assertEqual(json.loads(audit_snapshot(self.paths,RUN_ID,emit=lambda _:None).read_text())['status'],'passed')
        normalize_snapshot(self.paths,RUN_ID,'512MB',1,emit=lambda _:None)
        self.catalog=build_catalog(self.paths,RUN_ID,emit=lambda _:None)
        self.assertEqual(json.loads(research_check(self.paths,RUN_ID,verify_hashes=True,memory_limit='512MB',threads=1,emit=lambda _:None).read_text())['status'],'passed')
        self.config=replace(base,strategy='overnight',universe='funds',tickers=('SOXL',),rebalance='daily',holdings=1,max_weight=1,cash_reserve=0)

    def run_backtest(self,config=None):
        path=run_backtest(self.paths,RUN_ID,config or self.config,emit=lambda _:None,generate_pdf=False)
        report=json.loads(path.read_text())
        self.assertEqual(report['status'],'complete',report.get('error'))
        return path,report

    def test_full_fund_run_reconciles_and_loads_into_existing_reports(self):
        file,report=self.run_backtest()
        self.assertEqual(report['execution_model'],'close_to_open')
        self.assertEqual(set(report['input_tables']),{'funds','tickers','actions'})
        self.assertEqual(report['accounting']['status'],'passed')
        data=load_backtest_report(file.parent)
        self.assertEqual(data.equity[-1]['positions'],0)
        self.assertEqual(data.metrics['trading']['filled_orders'],2*(len(data.equity)-1))
        self.assertEqual({row['ticker'] for row in data.orders},{'SOXL'})
        self.assertIsNotNone(data.price_returns)
        self.assertEqual(len(data.price_returns.rows),len(data.equity)-1)
        self.assertIn('price_returns.csv',data.hashes)

    def test_price_calendar_ignores_capital_and_whole_share_rejections_and_detects_tampering(self):
        normal,_=self.run_backtest()
        tiny,_=self.run_backtest(replace(self.config,initial_capital=1))
        a,b=load_backtest_report(normal.parent),load_backtest_report(tiny.parent)
        self.assertEqual(b.metrics['trading']['filled_orders'],0)
        self.assertEqual(a.price_returns.monthly,b.price_returns.monthly)
        self.assertEqual(a.price_returns.annual,b.price_returns.annual)
        from shiny_alpha.reporting.price_returns import ensure_price_calendar
        with patch('shiny_alpha.reporting.price_returns.duckdb_module',side_effect=AssertionError('Cached calendar must be offline')):
            self.assertEqual(ensure_price_calendar(self.paths,tiny.parent).monthly,b.price_returns.monthly)
        from shiny_alpha.dashboard.figures import price_monthly_figure
        chart=price_monthly_figure(b)
        self.assertAlmostEqual(chart.data[0].z[0][2],b.price_returns.monthly[2019,3])
        self.assertIn('%{z:.2%}',chart.data[0].hovertemplate)
        with (tiny.parent/'price_returns.csv').open('a') as stream:
            stream.write('tampered\n')
        bad=load_backtest_report(tiny.parent)
        self.assertIsNone(bad.price_returns)
        self.assertIn('sidecar changed',bad.price_returns_error)

    def test_cli_backfills_existing_run_without_rerunning_or_altering_primary_results(self):
        file,_=self.run_backtest()
        from shiny_alpha.data.ingestion import checksum
        from shiny_alpha.reporting.price_returns import SOURCE_FILES,FILES
        before={name:checksum(file.parent/name) for name in SOURCE_FILES}
        for name in FILES:
            (file.parent/name).unlink()
        with patch('shiny_alpha.backtest.run.run_backtest',side_effect=AssertionError('No simulation rerun')):
            self.assertEqual(main(['--project-root',str(self.paths.root),'price-returns',RUN_ID,'--run',file.parent.name]),0)
        self.assertEqual(before,{name:checksum(file.parent/name) for name in SOURCE_FILES})
        self.assertIsNotNone(load_backtest_report(file.parent).price_returns)

    def test_same_single_fund_can_use_inverse_volatility_with_real_prior_risk_window(self):
        _,equal=self.run_backtest()
        _,inverse=self.run_backtest(replace(self.config,allocation='inverse_volatility'))
        self.assertEqual(equal['metrics'],inverse['metrics'])

    def test_fund_market_reuses_prices_risk_windows_and_scoped_actions(self):
        from shiny_alpha.research.fund_readiness import inspect_funds

        with ResearchCatalog(self.paths, self.catalog, '512MB', 1) as catalog:
            catalog.connection.execute('CREATE TEMP TABLE fixture_actions AS SELECT * FROM actions')
            catalog.connection.execute('CREATE OR REPLACE TEMP VIEW actions AS SELECT * FROM fixture_actions')
            dates = catalog.connection.execute(
                'SELECT date FROM funds WHERE ticker = ? AND date >= ? ORDER BY date LIMIT 3',
                ['SOXL', self.config.start],
            ).fetchall()
            first, second, third = (row[0] for row in dates)
            catalog.connection.executemany(
                'INSERT INTO fixture_actions(ticker,date,action,value) VALUES(?,?,?,?)',
                [('SOXL', first, 'dividend', 1), ('SOXL', second, 'split', 2),
                 ('SOXL', third, 'dividend', .5), ('SOXX', second, 'dividend', 1)],
            )
            market = FundMarket(catalog, self.config)
            market.connection = Mock(wraps=catalog.connection)
            self.assertEqual(inspect_funds(market)['funds'][0]['observations'], len(market.dates))
            for day in market.dates:
                market.bars(day, {'SOXL'})
                market.adjusted_closes_window(day, ['SOXL'], 20)
                market.actions(first, day, {'SOXL', 'SOXX'})
            self.assertEqual([(a.date, a.action, a.value)
                              for a in market.actions(first, second, {'SOXL'})],
                             [(second, 'split', 2)])
            self.assertEqual([a.date for a in market.actions(second, third, {'SOXL'})], [third])
            market.connection.execute.assert_not_called()

    def test_explicit_basket_reuses_allocators_and_past_only_return_interface(self):
        config=replace(self.config,tickers=('SOXL','SOXX'),holdings=2)
        file,_=self.run_backtest(config)
        data=load_backtest_report(file.parent)
        self.assertEqual({row['ticker'] for row in data.targets},{'SOXL','SOXX'})
        with ResearchCatalog(self.paths,self.catalog,'512MB',1) as catalog:
            market=FundMarket(catalog,config)
            window=market.returns_window(config.start,['SOXL'],20)
            self.assertEqual(len(window),20)
            self.assertTrue(all(row['date']<=config.start for row in window))

    def test_cli_uses_registered_overnight_template_and_required_selectors(self):
        source=Path(__file__).resolve().parents[2]/'configs/experiments/soxl_overnight.toml'
        target=self.paths.code/'configs/experiments/soxl_overnight.toml'
        target.parent.mkdir(parents=True)
        target.write_text(source.read_text().replace('configs/brokers/moomoo_malaysia.toml',self.config.fee_config))
        code=main(['--project-root',str(self.paths.root),'backtest',RUN_ID,'--universe','funds','--strategy','overnight',
            '--allocation','equal_weight','--start',str(self.config.start),'--end',str(self.config.end),
            '--no-pdf','--no-dashboard','--memory-limit','512MB','--threads','1'])
        self.assertEqual(code,0)
        from shiny_alpha.dashboard.data import index_runs
        runs,_=index_runs(self.paths)
        self.assertEqual({item.manifest['configuration']['sizing_mode'] for item in runs},{'compound','fixed_notional'})
        self.assertTrue(all((item.folder/'sizing_comparison.json').is_file() for item in runs))

    def test_fixed_budget_run_metrics_funding_replay_and_reports(self):
        file,manifest=self.run_backtest(replace(self.config,sizing_mode='fixed_notional',initial_capital=1000,daily_budget=1000))
        data=load_backtest_report(file.parent)
        self.assertTrue(data.funding)
        fixed=data.metrics['fixed_notional']
        self.assertAlmostEqual(fixed['net_pnl_usd'],data.equity[-1]['equity']+fixed['external_withdrawals_usd']-fixed['external_deposits_usd']-1000)
        self.assertIsNone(data.metrics['strategy_estimated_after_costs']['cagr'])
        self.assertIn('funding.csv',data.hashes)
        buys=[row for row in data.orders if row['side']=='buy' and row['status']=='filled']
        self.assertTrue(all(row['notional']+row['fees']<=1000+1e-9 for row in buys))
        self.assertEqual(manifest['accounting']['status'],'passed')

    def test_down_day_cli_runs_both_sizes_and_only_enters_on_negative_sessions(self):
        from shiny_alpha.dashboard.data import index_runs

        template = 'configs/experiments/soxl_overnight_down_day.toml'
        source = Path(__file__).resolve().parents[2] / template
        target = self.paths.code / template
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source.read_text().replace(
            'configs/brokers/moomoo_malaysia.toml', self.config.fee_config))
        status = main(['--project-root', str(self.paths.root), 'backtest', RUN_ID,
                       '--universe', 'funds', '--strategy', 'overnight_down_day',
                       '--allocation', 'equal_weight', '--start', str(self.config.start),
                       '--end', str(self.config.end), '--daily-budget', '1000',
                       '--no-pdf', '--no-dashboard', '--memory-limit', '512MB', '--threads', '1'])
        self.assertEqual(status, 0)
        runs, _ = index_runs(self.paths)
        self.assertEqual({r.manifest['configuration']['sizing_mode'] for r in runs},
                         {'compound', 'fixed_notional'})
        with ResearchCatalog(self.paths, self.catalog, '512MB', 1) as catalog:
            bars = catalog.connection.execute(
                'SELECT date, open, close FROM funds WHERE ticker = ? AND date BETWEEN ? AND ? ORDER BY date',
                ['SOXL', self.config.start, self.config.end],
            ).fetchall()
        eligible = {day: (close, next_open, next_day)
                    for (day, opening, close), (next_day, next_open, _) in zip(bars, bars[1:])
                    if close < opening}
        self.assertGreater(len(eligible), 0)
        self.assertLess(len(eligible), len(bars) - 1)
        self.assertTrue(any(opening == close for _, opening, close in bars[:-1]))
        self.assertTrue(any(opening < close for _, opening, close in bars[:-1]))
        for record in runs:
            data = load_backtest_report(record.folder)
            self.assertEqual(data.manifest['accounting']['status'], 'passed')
            self.assertEqual({row['decision_date'] for row in data.targets}, set(eligible))
            self.assertEqual([row['date'] for row in data.orders if row['side'] == 'sell'],
                             [exit_day for _, _, exit_day in eligible.values()])
            self.assertTrue(all(row['status'] == 'filled' for row in data.orders))
            self.assertEqual(len(data.price_returns.rows), len(bars) - 1)
            for row in data.price_returns.rows:
                entry = row['entry_date']
                expected = (eligible[entry][1] / eligible[entry][0] - 1
                            if entry in eligible else 0)
                self.assertAlmostEqual(row['return'], expected)
            self.assertTrue(all(row['date'] in eligible for row in data.funding))

    def test_paired_run_pins_inputs_and_plots_both_without_funding_in_pnl(self):
        from shiny_alpha.backtest.sizing import run_sizing_backtests
        from shiny_alpha.reporting.sizing import load_sizing_comparison,summary_rows
        from shiny_alpha.dashboard.figures import sizing_pnl_figure,sizing_monthly_figure,sizing_annual_figure
        from shiny_alpha.research.fixed_notional import pnl_points
        file=run_sizing_backtests(self.paths,RUN_ID,self.config,emit=lambda _:None,generate_pdf=False)
        data=load_backtest_report(file.parent)
        pair=load_sizing_comparison(data)
        self.assertEqual(len(pair),2)
        self.assertEqual(pair[0].price_returns.monthly,pair[1].price_returns.monthly)
        self.assertEqual(len(sizing_pnl_figure(pair).data),2)
        self.assertEqual(len(sizing_annual_figure(pair).data),2)
        fixed=pair[1]
        self.assertEqual(sizing_pnl_figure(pair).data[1].y[-1],fixed.metrics['fixed_notional']['net_pnl_usd'])
        chart=sizing_monthly_figure(fixed)
        march=sum(row['daily_pnl'] for row in pnl_points(fixed) if row['date'].month==3 and row['date'].year==2019)
        self.assertAlmostEqual(chart.data[0].z[0][2],march)
        self.assertIn('$%{z:,.2f}',chart.data[0].hovertemplate)
        self.assertEqual(len(summary_rows(pair)),2)
        if importlib.util.find_spec('reportlab') and importlib.util.find_spec('pypdf'):
            from shiny_alpha.reporting.pdf import create_backtest_pdf
            from pypdf import PdfReader
            for report in pair:
                pdf=create_backtest_pdf(self.paths,RUN_ID,report.folder.name,emit=lambda _:None)
                text='\n'.join(page.extract_text() for page in PdfReader(pdf).pages)
                self.assertIn('Compound and fixed-notional sizing',text)
                self.assertIn('monthly P&L',text)
                self.assertIn('Overnight price returns',text)
        with (fixed.folder/'funding.csv').open('a') as stream:stream.write('tampered\n')
        with self.assertRaises((ValueError,KeyError)):load_sizing_comparison(data)


if __name__=='__main__':
    unittest.main()

"""Full orchestration with local ZIP fixtures; never use real API credentials."""
from dataclasses import replace
from datetime import date
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.core.config import DownloadSettings
from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.full_pipeline import data_pipeline
from shiny_alpha.data.ingestion import checksum
from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.backtest.models import Action,Bar,BacktestDataError
from shiny_alpha.data.storage.catalog import ResearchCatalog
from shiny_alpha.execution.action_reviews import SplitReview
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import RUN_ID


class LocalBulkClient:
    def __init__(self,source,fail=None):
        self.source,self.fail,self.calls=source,fail,[]
    def download_bulk(self,table,target,progress):
        self.calls.append(table)
        if table==self.fail:
            raise RuntimeError('Upstream URL contains api_key=DO_NOT_LOG_THIS')
        shutil.copyfile(self.source/f'{table}.csv.zip',target)
        return {'bytes':target.stat().st_size,'http_last_modified':None}


@unittest.skipUnless(importlib.util.find_spec('duckdb'),'Install .[research]')
class DataPipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='full pipeline ')
        self.addCleanup(self.temp.cleanup)
        self.seed,_,self.catalog,_,self.config=prepare_backtest(Path(self.temp.name)/'seed')
        self.source=self.seed.raw/'sharadar/snapshots'/RUN_ID
        source=json.loads((self.source/'manifest.json').read_text())
        self.settings=DownloadSettings(tables=tuple(source['requested_tables']),retry_delay_seconds=0)
        root=Path(self.temp.name)/'destination with spaces'
        (root/'code').mkdir(parents=True)
        (root/'data').mkdir()
        self.paths=ProjectPaths.discover(root)
        self.tldr = self.paths.code / "TLDR.md"
        self.tldr_original = (
            b'\xef\xbb\xbfSNAPSHOT_ID="existing-snapshot"\r\n\r\n'
            b'shiny-alpha backtest "$SNAPSHOT_ID"\r\n'
            b"export SNAPSHOT_ID='existing-snapshot'  # preserve this comment\r\n"
            b'SNAPSHOT_ID="$(some command)"\r\n'
            b'Other notes: existing-snapshot.\r\n'
        )
        self.tldr.write_bytes(self.tldr_original)
    def run_pipeline(self,**kwargs):
        return data_pipeline(self.paths,memory_limit='512MB',threads=1,emit=lambda _:None,**kwargs)

    def test_one_command_downloads_all_configured_tables_and_publishes_after_preflight(self):
        client=LocalBulkClient(self.source)
        file=self.run_pipeline(settings=self.settings,client=client)
        report=json.loads(file.read_text())
        self.assertEqual(report['status'],'complete',report)
        self.assertEqual(client.calls,list(self.settings.tables))
        self.assertEqual(set(report['stages']),{'download','processing','preflight','publication'})
        self.assertEqual(report['backtest_readiness'],'ready_with_review_items')
        self.assertTrue(any('Delisted securities are retained' in warning for warning in report['warnings']))
        pointer=json.loads((self.paths.data/'catalog/current.json').read_text())
        self.assertEqual(pointer['snapshot'],report['snapshot'])
        self.assertEqual(pointer['pipeline_report'],file.relative_to(self.paths.root).as_posix())
        snapshot = pointer["snapshot"].encode("ascii")
        expected = self.tldr_original.replace(b'"existing-snapshot"', b'"' + snapshot + b'"')
        expected = expected.replace(b"'existing-snapshot'", b"'" + snapshot + b"'")
        self.assertEqual(self.tldr.read_bytes(), expected)
        self.assertEqual(report["tldr_snapshot"],
                         {"status": "updated", "snapshot": pointer["snapshot"], "assignments": 2})

    def test_interrupted_download_resumes_completed_tables_and_redacts_upstream_messages(self):
        bad=LocalBulkClient(self.source,fail='stocks')
        file=self.run_pipeline(settings=self.settings,client=bad)
        first=json.loads(file.read_text())
        self.assertEqual(first['status'],'failed')
        self.assertTrue(first['snapshot'])
        self.assertNotIn('DO_NOT_LOG_THIS',file.read_text())
        self.assertEqual(self.tldr.read_bytes(), self.tldr_original)
        self.assertNotIn("tldr_snapshot", first)
        good=LocalBulkClient(self.source)
        result=json.loads(self.run_pipeline(resume=first['workflow_id'],client=good).read_text())
        self.assertEqual(result['status'],'complete',result)
        self.assertNotIn('descriptions',good.calls)
        self.assertNotIn('tickers',good.calls)
        self.assertIn('stocks',good.calls)

    def test_existing_snapshot_and_completed_resume_never_read_env_or_download(self):
        with patch('shiny_alpha.data.full_pipeline.load_env',side_effect=AssertionError('credential read')):
            file=data_pipeline(self.seed,snapshot=RUN_ID,memory_limit='512MB',threads=1,emit=lambda _:None)
            report=json.loads(file.read_text())
            self.assertEqual(report['status'],'complete',report)
            resumed=data_pipeline(self.seed,resume=report['workflow_id'],memory_limit='512MB',threads=1,emit=lambda _:None)
        self.assertEqual(json.loads(resumed.read_text())['status'],'complete')
        # A later failed verification cannot display a previous successful
        # attempt's readiness/publication as the current result.
        with (self.source/'stocks.csv.zip').open('ab') as archive:
            archive.write(b'changed after completion')
        with patch('shiny_alpha.data.full_pipeline.load_env',side_effect=AssertionError('credential read')):
            failed=data_pipeline(self.seed,resume=report['workflow_id'],memory_limit='512MB',threads=1,emit=lambda _:None)
        failed_report=json.loads(failed.read_text())
        self.assertEqual(failed_report['status'],'failed')
        self.assertNotIn('backtest_readiness',failed_report)
        self.assertNotIn('publication',failed_report['stages'])
        self.assertTrue(failed_report['attempts'])

    def test_strict_preflight_failure_preserves_the_published_pointer(self):
        first=self.run_pipeline(settings=self.settings,client=LocalBulkClient(self.source))
        self.assertEqual(json.loads(first.read_text())['status'],'complete')
        pointer=self.paths.data/'catalog/current.json'
        digest=checksum(pointer)
        from shiny_alpha.research.preflight import inspect_market
        def warning(market, **options):
            result=inspect_market(market, **options)
            result['warnings'].append('Synthetic unresolved event')
            return result
        with patch('shiny_alpha.research.preflight.inspect_market',side_effect=warning):
            file=self.run_pipeline(settings=self.settings,client=LocalBulkClient(self.source),strict=True)
        self.assertEqual(json.loads(file.read_text())['status'],'failed')
        self.assertEqual(checksum(pointer),digest)

    def test_refresh_prunes_only_unreferenced_older_snapshots_after_publication(self):
        def refresh(snapshot, **options):
            with patch("shiny_alpha.data.ingestion.new_run_id", return_value=snapshot):
                file = self.run_pipeline(settings=self.settings, client=LocalBulkClient(self.source), **options)
            report = json.loads(file.read_text())
            self.assertEqual(report["status"], "complete", report)
            return report

        pinned = "20261109T000000Z_00000001"
        old = "20261110T000000Z_00000002"
        new = "20261111T000000Z_00000003"
        previous = refresh(pinned)
        (self.paths.data / "experiments/backtests" / pinned / "saved").mkdir(parents=True)
        refresh(old, keep_snapshots=True)
        report = refresh(new)
        self.assertEqual(report["retention"]["removed"], [old])
        self.assertIn(pinned, report["retention"]["kept"])
        raw = self.paths.raw / "sharadar/snapshots"
        normalized = self.paths.data / "normalized/sharadar"
        self.assertTrue((raw / pinned).exists())
        self.assertTrue((raw / new).exists())
        self.assertFalse((raw / old).exists())
        self.assertFalse((normalized / old).exists())
        self.assertFalse(list((self.paths.data / "catalog").glob(f"sharadar_{old}_*.duckdb")))
        self.assertTrue((self.paths.data / "experiments/pipelines" / old).is_dir())
        report = json.loads(self.run_pipeline(resume=previous["workflow_id"]).read_text())
        self.assertEqual(report["status"], "failed")
        self.assertIn("newer download is already published", report["failure"]["message"])
        pointer = self.paths.data / "catalog/current.json"
        self.assertEqual(json.loads(pointer.read_text())["snapshot"], new)

    def test_missing_bundle_tables_are_rejected_before_network_or_credentials(self):
        client=LocalBulkClient(self.source)
        with patch('shiny_alpha.data.full_pipeline.load_env',side_effect=AssertionError('credential read')):
            file=self.run_pipeline(settings=replace(self.settings,tables=('stocks',)),client=client)
        self.assertEqual(json.loads(file.read_text())['status'],'failed')
        self.assertEqual(client.calls,[])
        self.assertIn('fundamentals',json.loads(file.read_text())['failure']['message'])

    def test_invalid_resources_fail_before_download(self):
        client=LocalBulkClient(self.source)
        with self.assertRaises(ValueError):
            data_pipeline(self.paths,settings=self.settings,client=client,memory_limit='16GB',threads=0,emit=lambda _:None)
        self.assertEqual(client.calls,[])

    def test_resume_retains_strict_and_no_publish_policies(self):
        strict_file=self.run_pipeline(settings=self.settings,client=LocalBulkClient(self.source),strict=True)
        strict_report=json.loads(strict_file.read_text())
        self.assertEqual(strict_report['status'],'failed')
        resumed=json.loads(self.run_pipeline(resume=strict_report['workflow_id']).read_text())
        self.assertEqual(resumed['status'],'failed')
        self.assertTrue(resumed['configuration']['strict'])
        self.assertFalse((self.paths.data/'catalog/current.json').exists())
        candidate=self.run_pipeline(snapshot=strict_report['snapshot'],publish=False)
        self.assertEqual(json.loads(candidate.read_text())['status'],'complete')
        report=json.loads(self.run_pipeline(resume=candidate.parent.name).read_text())
        self.assertFalse(report['stages']['publication']['result']['published'])
        self.assertEqual(self.tldr.read_bytes(), self.tldr_original)
        self.assertNotIn("tldr_snapshot", report)
        self.assertFalse((self.paths.data/'catalog/current.json').exists())

    def test_resume_retains_custom_benchmark(self):
        file=self.run_pipeline(settings=self.settings,client=LocalBulkClient(self.source),benchmark='NOT_IN_FIXTURE')
        report=json.loads(file.read_text())
        self.assertEqual(report['status'],'failed')
        resumed=json.loads(self.run_pipeline(resume=report['workflow_id']).read_text())
        self.assertEqual(resumed['status'],'failed')
        self.assertEqual(resumed['configuration']['benchmark'],'NOT_IN_FIXTURE')
        self.assertFalse((self.paths.data/'catalog/current.json').exists())

    def test_reviewed_split_uses_permanent_id_and_does_not_duplicate_provider_event(self):
        day=date(2019,4,3)
        review=SplitReview('00123','OLD_LABEL',day,.1,'Verified synthetic split',('https://example.test/source',))
        with ResearchCatalog(self.seed,self.catalog,'512MB',1) as catalog:
            market=CatalogMarket(catalog,self.config,action_reviews=[review])
            events=market.actions(date(2019,4,2),day,['AAPL'])
            self.assertEqual([(e.ticker,e.action,e.value) for e in events],[('AAPL','split',.1)])
        with ResearchCatalog(self.seed,self.catalog,'512MB',1) as catalog:
            catalog.connection.execute("CREATE TEMP TABLE extra_actions AS SELECT * FROM actions")
            catalog.connection.execute("INSERT INTO extra_actions(ticker,date,action,value) VALUES ('AAPL',DATE '2019-04-03','split',.1)")
            catalog.connection.execute('CREATE OR REPLACE TEMP VIEW actions AS SELECT * FROM extra_actions')
            market=CatalogMarket(catalog,self.config,action_reviews=[review])
            self.assertEqual(len(market.actions(date(2019,4,2),day,['AAPL'])),1)
            market.action_reviews=[replace(review,ratio=.2)]
            with self.assertRaisesRegex(BacktestDataError,'conflicts'):
                market.actions(date(2019,4,2),day,['AAPL'])
            from shiny_alpha.research.preflight import inspect_market
            self.assertEqual(inspect_market(market)['reviewed_split_conflicts']['count'],1)
            market.action_reviews=[replace(review,security_id='DIFFERENT_COMPANY')]
            self.assertEqual(len(market.actions(date(2019,4,2),day,['AAPL'])),1)


if __name__=='__main__':
    unittest.main()

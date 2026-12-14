import csv
from dataclasses import replace
from datetime import date
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.backtest.run import run_backtest
from shiny_alpha.data.storage.catalog import ResearchCatalog
from shiny_alpha.signals.momentum import MomentumSignal
from shiny_alpha.strategies.registry import STRATEGIES, StrategyDefinition, strategy_definition
from shiny_alpha.universe.selection import HistoricalSp500, AllEquities, UniverseFilteredSignal
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import RUN_ID


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research] for universe integration tests")
class UniverseBacktestTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny universe ")
        self.addCleanup(self.temporary.cleanup)
        rows = [["2018-12-31", "historical", "OLD"], ["2019-03-31", "historical", "OLD"],
                ["2019-05-01", "removed", "OLD"], ["2019-05-01", "added", "AAPL"],
                ["2019-06-30", "historical", "AAPL"], ["2026-11-16", "current", "AAPL"]]
        self.paths, _, self.catalog, _, config = prepare_backtest(Path(self.temporary.name) / "project", sp500_rows=rows)
        self.config = replace(config, universe="sp500")

    def test_effective_membership_keeps_historical_delisted_members_and_excludes_future_additions(self):
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            market = CatalogMarket(catalog, self.config)
            signal = UniverseFilteredSignal(MomentumSignal(self.config), HistoricalSp500(market))
            self.assertEqual([row.ticker for row in signal.candidates(market, date(2019, 4, 30))], ["OLD"])
            self.assertEqual([row.ticker for row in signal.candidates(market, date(2019, 5, 1))], ["AAPL"])

    def test_reversal_ranks_known_losers_at_decision_close_before_membership_filter(self):
        config = replace(self.config, strategy="reversal")
        asof = date(2019, 4, 30)
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            # Apr 23 is five benchmark sessions before Apr 30 in the fixture.
            catalog.connection.execute("""
                CREATE TEMP TABLE reversal_fixture AS SELECT * REPLACE (
                    CASE WHEN date = DATE '2019-04-23' THEN 100
                         WHEN date = DATE '2019-04-30' AND ticker = 'OLD' THEN 90
                         WHEN date = DATE '2019-04-30' AND ticker = 'AAPL' THEN 80
                         WHEN date > DATE '2019-04-30' THEN 200
                         ELSE closeadj END AS closeadj) FROM stocks
            """)
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW stocks AS SELECT * FROM reversal_fixture")
            market = CatalogMarket(catalog, config)
            signal = strategy_definition("reversal").factory(config)
            ranked = signal.candidates(market, asof)
            self.assertEqual([row.ticker for row in ranked], ["AAPL", "OLD"])
            self.assertAlmostEqual(ranked[0].score, .20)
            self.assertAlmostEqual(ranked[1].score, .10)
            filtered = UniverseFilteredSignal(signal, HistoricalSp500(market))
            self.assertEqual([row.ticker for row in filtered.candidates(market, asof)], ["OLD"])

    def test_indicator_profiles_allow_either_equity_universe_from_cli(self):
        from shiny_alpha.interfaces.cli import main
        from shiny_alpha.reporting.analysis import load_backtest_report, select_backtest

        for strategy in ("rsi", "bollinger"):
            template = strategy_definition(strategy).default_experiment
            source = Path(__file__).resolve().parents[2] / template
            target = self.paths.code / template
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text().replace(
                "configs/brokers/moomoo_malaysia.toml", self.config.fee_config))
            for universe in ("sp500", "all"):
                with self.subTest(strategy=strategy, universe=universe):
                    status = main([
                        "--project-root", str(self.paths.root), "backtest", RUN_ID,
                        "--universe", universe, "--strategy", strategy, "--allocation", "equal_weight",
                        "--start", str(self.config.start), "--end", "2019-03-12",
                        "--memory-limit", "512MB", "--threads", "1", "--no-pdf", "--no-dashboard",
                    ])
                    self.assertEqual(status, 0)
                    data = load_backtest_report(select_backtest(self.paths, RUN_ID, "latest"))
                    self.assertEqual(data.manifest["accounting"]["status"], "passed")
                    self.assertEqual(data.manifest["configuration"]["strategy"], strategy)
                    self.assertEqual(data.manifest["configuration"]["universe"], universe)
                    self.assertEqual(len(data.decisions), len(data.equity))
                    self.assertEqual("sp500" in data.manifest["input_tables"], universe == "sp500")

    def test_reversal_cli_uses_weekly_profile_and_next_session_execution(self):
        from shiny_alpha.interfaces.cli import main
        from shiny_alpha.reporting.analysis import load_backtest_report, select_backtest

        template = strategy_definition("reversal").default_experiment
        source = Path(__file__).resolve().parents[2] / template
        target = self.paths.code / template
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source.read_text().replace(
            "configs/brokers/moomoo_malaysia.toml", self.config.fee_config))
        code = main(["--project-root", str(self.paths.root), "backtest", RUN_ID,
                     "--universe", "sp500", "--strategy", "reversal", "--allocation", "equal_weight",
                     "--start", str(self.config.start), "--end", str(self.config.end),
                     "--memory-limit", "512MB", "--threads", "1", "--no-pdf", "--no-dashboard"])
        self.assertEqual(code, 0)
        data = load_backtest_report(select_backtest(self.paths, RUN_ID, "latest"))
        self.assertEqual(data.manifest["configuration"]["reversal_lookback_sessions"], 5)
        self.assertEqual(data.manifest["accounting"]["status"], "passed")
        for row in data.decisions[1:]:
            self.assertEqual(row["decision_date"].weekday(), 4)
            self.assertEqual(row["execution_date"].weekday(), 0)
        self.assertGreater(len(data.decisions), 10)
        self.assertTrue(data.orders)
        self.assertIn("sp500", data.manifest["input_tables"])

    def test_index_membership_uses_permanent_identity_when_price_labels_differ(self):
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            catalog.connection.execute("CREATE TEMP TABLE changed_metadata AS "
                "SELECT * REPLACE(CASE WHEN ticker='OLD' THEN 'OLD1' ELSE ticker END AS ticker) FROM tickers "
                "UNION ALL SELECT * REPLACE('SF2' AS \"table\") FROM tickers WHERE ticker='OLD'")
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW tickers AS SELECT * FROM changed_metadata")
            catalog.connection.execute("CREATE TEMP TABLE changed_actions AS SELECT ticker,date,action,value,contraticker FROM actions")
            catalog.connection.execute("INSERT INTO changed_actions VALUES ('OLD1',DATE '2019-03-01','tickerchangefrom',NULL,'OLD')")
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW actions AS SELECT * FROM changed_actions")
            catalog.connection.execute("CREATE TEMP TABLE changed_membership AS SELECT * REPLACE("
                "CASE WHEN ticker='OLD' THEN 'OLD1' ELSE ticker END AS ticker) FROM sp500")
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW sp500 AS SELECT * FROM changed_membership")
            market = CatalogMarket(catalog, self.config)
            signal = UniverseFilteredSignal(MomentumSignal(self.config), HistoricalSp500(market))
            self.assertEqual([row.ticker for row in signal.candidates(market, date(2019, 4, 30))], ["OLD"])
            self.assertEqual(market.source_security_ids["OLD1"], market.security_id("OLD"))

    def test_completed_run_records_selectors_membership_audit_and_extra_data_integrity(self):
        path = run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None, generate_pdf=False)
        manifest = json.loads(path.read_text())
        self.assertEqual(manifest["status"], "complete", manifest)
        self.assertEqual(manifest["configuration"]["universe"], "sp500")
        self.assertEqual(manifest["configuration"]["strategy"], "momentum")
        self.assertEqual(manifest["dividend_unit_policy"]["provider_basis"], "split_adjusted")
        self.assertIn("sp500", manifest["input_tables"])
        with (path.parent / "decisions.csv").open(newline="") as source:
            decisions = list(csv.DictReader(source))
        self.assertTrue(all(row["universe"] == "sp500" and row["strategy"] == "momentum" for row in decisions))
        self.assertTrue(all(row["universe_size"] == "1" for row in decisions))
        self.assertEqual(decisions[0]["universe_reference_date"], "2018-12-31")
        self.assertIn("Universe: `sp500`", (path.parent / "report.md").read_text())

    def test_all_universe_preserves_the_existing_candidate_list(self):
        config = replace(self.config, universe="all")
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            market = CatalogMarket(catalog, config)
            strategy = MomentumSignal(config)
            wrapped = UniverseFilteredSignal(strategy, AllEquities(market))
            self.assertEqual(strategy.candidates(market, date(2019, 2, 28)), wrapped.candidates(market, date(2019, 2, 28)))
            self.assertEqual({row.ticker for row in wrapped.candidates(market, date(2019, 2, 28))}, {"AAPL", "OLD"})

    def test_additional_strategy_runs_through_same_engine_and_verifies_its_required_tables(self):
        class CashSignal:
            def __init__(self, config):
                pass
            def candidates(self, market, asof):
                return []
        with patch.dict(STRATEGIES, {"test_cash": StrategyDefinition(CashSignal, frozenset({"fundamentals"}))}):
            config = replace(self.config, strategy="test_cash", universe="all")
            path = run_backtest(self.paths, RUN_ID, config, emit=lambda line: None, generate_pdf=False)
        manifest = json.loads(path.read_text())
        self.assertEqual(manifest["status"], "complete", manifest)
        self.assertIn("fundamentals", manifest["input_tables"])
        self.assertEqual(manifest["metrics"]["strategy_estimated_after_costs"]["final_equity"], 5000)
        self.assertTrue((path.parent / "report.md").read_text().startswith("# Test Cash research backtest"))

    def test_missing_registered_strategy_inputs_fail_instead_of_falling_back_to_momentum(self):
        with patch.dict(STRATEGIES, {"test_missing": StrategyDefinition(lambda config: None, frozenset({"not_downloaded"}))}):
            config = replace(self.config, strategy="test_missing")
            path = run_backtest(self.paths, RUN_ID, config, emit=lambda line: None, generate_pdf=False)
        manifest = json.loads(path.read_text())
        self.assertEqual(manifest["status"], "failed")
        self.assertIn("not_downloaded", manifest["error"])
        self.assertFalse((path.parent / "metrics.json").exists())

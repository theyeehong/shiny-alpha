import contextlib
import csv
from dataclasses import replace
from datetime import date
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.backtest.models import BacktestDataError
from shiny_alpha.backtest.run import run_backtest
from shiny_alpha.data.ingestion import write_json
from shiny_alpha.data.storage.catalog import ResearchCatalog
from shiny_alpha.data.storage.engine import literal
from shiny_alpha.interfaces.cli import main
from shiny_alpha.signals.momentum import CompositeMomentumSignal, MomentumSignal
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import RUN_ID


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research] for momentum integration tests")
class MomentumBacktestTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="shiny alpha ")
        self.addCleanup(self.temporary.cleanup)
        self.paths, self.normalized, self.catalog, self.checks, self.config = prepare_backtest(
            Path(self.temporary.name) / "project with spaces")

    def test_complete_run_creates_costed_ledgers_metrics_and_lineage(self):
        path = run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None, generate_pdf=False)
        result = json.loads(path.read_text())
        self.assertEqual(result["status"], "complete", result)
        self.assertEqual(result["metrics"]["sessions"], 86)
        self.assertTrue(result["input_integrity"]["sha256_verified"])
        self.assertTrue((path.parent / "metrics.json").is_file())
        with (path.parent / "orders.csv").open(newline="") as source:
            orders = list(csv.DictReader(source))
        fills = [row for row in orders if row["status"] == "filled"]
        self.assertTrue(fills)
        self.assertTrue(all(row["decision_date"] < row["date"] for row in fills))
        self.assertTrue(any(row["ticker"] == "OLD" for row in fills))
        self.assertTrue(all(float(row["cash_after"]) >= 0 for row in fills))

    def test_month_end_preview_matches_extended_run_and_keeps_ledgers_separate(self):
        def run(end):
            config = replace(self.config, end=end)
            path = run_backtest(self.paths, RUN_ID, config, emit=lambda _: None, generate_pdf=False)
            result = json.loads(path.read_text())
            self.assertEqual(result["status"], "complete", result)
            return path.parent, result

        folder, result = run(date(2019, 6, 28))
        preview = result["next_rebalance"]
        self.assertEqual((preview["status"], preview["decision_date"], preview["execution_date"]),
                         ("ready", "2019-06-28", "2019-07-01"))
        self.assertIn("## Next rebalance", (folder / "report.md").read_text())
        with (folder / "targets.csv").open(newline="") as source:
            self.assertNotIn("2019-06-28", {row["decision_date"] for row in csv.DictReader(source)})
        extended, result = run(date(2019, 7, 1))
        self.assertEqual(result["next_rebalance"]["status"], "waiting_for_month_end")
        with (extended / "targets.csv").open(newline="") as source:
            expected = {row["ticker"]: row["target_quantity"] for row in csv.DictReader(source)
                        if row["decision_date"] == "2019-06-28"}
        self.assertTrue(expected)
        self.assertEqual({row["ticker"]: row["target_shares"] for row in preview["positions"]
                          if row["rank"] is not None}, expected)

        _, terminal = run(date(2020, 6, 30))
        self.assertEqual(terminal["next_rebalance"]["status"], "ready")
        self.assertEqual(terminal["next_rebalance"]["decision_date"], "2020-06-30")
        self.assertIsNone(terminal["next_rebalance"]["execution_date"])

    def test_reviewed_otc_notice_is_replayed_and_excludes_later_entries(self):
        notice = self.paths.code / "configs/data/otc_notices.toml"
        notice.parent.mkdir(parents=True)
        notice.write_text(
            'version = 1\n[[notices]]\nsecurity_id = "00456"\n'
            'published_at = 2019-03-15T17:30:00-04:00\nlast_exchange_session = 2019-03-18\n'
            'source = "https://example.com/notice"\nexchange_session_source = "https://example.com/suspension"\n',
            encoding="utf-8",
        )
        path = run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None, generate_pdf=False)
        manifest = json.loads(path.read_text())
        self.assertEqual(manifest["status"], "complete", manifest)
        self.assertEqual(manifest["accounting"]["status"], "passed")
        self.assertTrue(manifest["otc_notices"]["sha256"])
        with (path.parent / "orders.csv").open(newline="") as source:
            fills = [row for row in csv.DictReader(source)
                     if row["status"] == "filled" and row["ticker"] == "OLD"]
        buy, sell = fills
        self.assertEqual(buy["side"], "buy")
        self.assertEqual((sell["side"], sell["reason"], sell["decision_date"], sell["date"]),
                         ("sell", "announced_otc_move", "2019-03-15", "2019-03-18"))

    def test_minimum_variance_reweights_same_momentum_picks_and_skips_multi_session_returns(self):
        config = replace(self.config, allocation="minimum_variance", covariance_sessions=60)
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            market = CatalogMarket(catalog, config)
            catalog.connection.execute("""
                CREATE TEMP TABLE gapped_prices AS SELECT * FROM stocks
                WHERE NOT (ticker = 'AAPL' AND date = DATE '2019-02-27')
            """)
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW stocks AS SELECT * FROM gapped_prices")
            returns = market.returns_window(date(2019, 2, 28), ["AAPL", "OLD"], 60)
            self.assertEqual(sum(row["ticker"] == "AAPL" for row in returns), 58)
            self.assertEqual(sum(row["ticker"] == "OLD" for row in returns), 60)
            self.assertNotIn(("AAPL", date(2019, 2, 28)), {(row["ticker"], row["date"]) for row in returns})

        def run(profile):
            path = run_backtest(self.paths, RUN_ID, profile, emit=lambda _: None, generate_pdf=False)
            record = json.loads(path.read_text())
            self.assertEqual(record["status"], "complete", record.get("error"))
            self.assertEqual(record["accounting"]["status"], "passed")
            with (path.parent / "targets.csv").open(newline="") as stream:
                targets = list(csv.DictReader(stream))
            with (path.parent / "decisions.csv").open(newline="") as stream:
                decisions = list(csv.DictReader(stream))
            return targets, decisions

        minimum, decisions = run(config)
        equal, _ = run(self.config)
        key = lambda rows: [(r["decision_date"], r["rank"], r["ticker"]) for r in rows]
        self.assertEqual(key(minimum), key(equal))
        self.assertTrue(any(abs(float(row["weight"]) - .5) > 1e-6 for row in minimum))
        self.assertTrue(all((row["allocation_status"], row["allocation_covariance_rows"]) == ("minimum_variance", "60")
                            for row in decisions))

    def test_future_price_changes_do_not_change_past_momentum_or_risk(self):
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            market = CatalogMarket(catalog, self.config)
            asof = date(2019, 2, 28)
            before = MomentumSignal(self.config).candidates(market, asof)
            catalog.connection.execute(
                "CREATE TEMP TABLE changed_prices AS SELECT * REPLACE ("
                f"CASE WHEN date>{literal(asof.isoformat())} THEN closeadj*100 ELSE closeadj END AS closeadj, "
                f"CASE WHEN date>{literal(asof.isoformat())} THEN closeunadj*100 ELSE closeunadj END AS closeunadj) FROM stocks"
            )
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW stocks AS SELECT * FROM changed_prices")
            after = MomentumSignal(self.config).candidates(market, asof)
            self.assertEqual(before, after)
            self.assertEqual({item.ticker for item in before}, {"AAPL", "OLD"})
            self.assertTrue(all(record["date"] <= asof for record in market.returns_window(asof, ["AAPL"], 63)))

    @unittest.skipUnless(importlib.util.find_spec("numba"), "Install .[indicators] for batched parity")
    def test_batched_momentum_matches_sql_with_sparse_and_adjusted_prices(self):
        from shiny_alpha.signals.batched_momentum import BatchedMomentumSignal
        from shiny_alpha.strategies.rebalance import scheduled_decision

        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            catalog.connection.execute(
                "CREATE TEMP TABLE changed_prices AS SELECT * REPLACE ("
                "CASE WHEN ticker='AAPL' AND date<DATE '2019-01-01' THEN closeadj/2 "
                "WHEN date>=DATE '2019-06-01' THEN closeadj*10 ELSE closeadj END AS closeadj) "
                "FROM stocks WHERE NOT (ticker='OLD' AND date=DATE '2018-12-10')"
            )
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW stocks AS SELECT * FROM changed_prices")
            market = CatalogMarket(catalog, self.config)
            backends = ["batched_cpu"]
            if os.getenv("NUMBA_ENABLE_CUDASIM") == "1" and importlib.util.find_spec("numba_cuda"):
                backends.append("cuda")
            for backend in backends:
                for period, anchor in [(6, "rolling_calendar"), (12, "month_end")]:
                    with self.subTest(backend=backend, period=period, anchor=anchor):
                        config = replace(self.config, lookback_months=period, momentum_anchor=anchor,
                                         indicator_backend=backend, rebalance="weekly")
                        decisions = [market.previous_session(market.dates[0])]
                        decisions.extend(day for day, following in zip(market.dates, market.dates[1:])
                                         if scheduled_decision(day, following, "weekly"))
                        sql, batch = MomentumSignal(config), BatchedMomentumSignal(config, market)
                        for day in decisions:
                            expected, actual = sql.candidates(market, day), batch.candidates(market, day)
                            self.assertEqual([(item.ticker, item.security_id) for item in actual],
                                             [(item.ticker, item.security_id) for item in expected])
                            for wanted, result in zip(expected, actual):
                                self.assertAlmostEqual(wanted.score, result.score, places=13)
                                self.assertAlmostEqual(wanted.volatility, result.volatility, places=12)
                                self.assertAlmostEqual(wanted.average_dollar_volume, result.average_dollar_volume, places=6)
                                self.assertEqual(wanted.raw_close, result.raw_close)

    def test_sweep_links_each_sizing_and_preserves_fixed_positions(self):
        from shiny_alpha.backtest.sizing import run_sizing_backtests
        from shiny_alpha.reporting.analysis import load_backtest_report
        from shiny_alpha.reporting.momentum import comparison_series, load_momentum_comparison

        config = replace(self.config, lookback_months=[6, 12], rebalance="weekly")
        primary = run_sizing_backtests(self.paths, RUN_ID, config, sizing="both",
                                       generate_pdf=False, emit=lambda _: None)
        selected = load_backtest_report(primary.parent)
        members = load_momentum_comparison(selected)
        self.assertEqual(len(members), 4)
        series = comparison_series(members)
        self.assertEqual({mode: set(lookbacks) for mode, lookbacks in series.items()},
                         {"compound": {6, 12}, "fixed_notional": {6, 12}})
        for member in members:
            options = member.manifest["configuration"]
            if options["sizing_mode"] != "fixed_notional":
                continue
            with (member.folder / "orders.csv").open(newline="") as source:
                fills = [row for row in csv.DictReader(source) if row["status"] == "filled"]
            self.assertCountEqual([(row["ticker"], row["side"]) for row in fills],
                                  [("AAPL", "buy"), ("OLD", "buy")])
            self.assertEqual(member.manifest["accounting"]["status"], "passed")
            points = series["fixed_notional"][options["lookback_months"]]
            self.assertAlmostEqual(points[-1][1], member.metrics["fixed_notional"]["net_pnl_usd"])

        if importlib.util.find_spec("reportlab"):
            from shiny_alpha.reporting.pdf import create_backtest_pdfs
            documents = dict(create_backtest_pdfs(self.paths, RUN_ID, primary.parent.name, emit=lambda _: None))
            self.assertIn("backtest_6m_compound.pdf", documents)
            self.assertIn("backtest_12m_fixed_notional_trades.pdf", documents)
            self.assertIn("backtest_timing.pdf", documents)
            self.assertEqual(len(documents), 10)
            self.assertTrue(documents["backtest_momentum_comparison.pdf"].read_bytes().startswith(b"%PDF-"))

    def test_resume_reuses_a_reconciled_completed_portfolio_and_runs_the_missing_size(self):
        from shiny_alpha.backtest.sizing import run_sizing_backtests
        from shiny_alpha.reporting.analysis import load_backtest_report
        from shiny_alpha.reporting.sizing import load_sizing_comparison

        original = run_backtest(self.paths, RUN_ID, self.config, generate_pdf=False, emit=lambda _: None)
        previous = original.read_bytes()
        with patch("shiny_alpha.backtest.run.run_backtest", wraps=run_backtest) as runner:
            resumed = run_sizing_backtests(self.paths, RUN_ID, self.config, sizing="both", resume=True,
                                           generate_pdf=False, emit=lambda _: None)
        runner.assert_called_once()
        self.assertEqual(runner.call_args.args[2].sizing_mode, "fixed_notional")
        primary = load_backtest_report(resumed.parent)
        self.assertEqual(primary.manifest["reused_from"]["run"], original.parent.name)
        self.assertEqual(len(load_sizing_comparison(primary)), 2)
        self.assertTrue((primary.folder / primary.manifest["accounting"]["report"]).is_file())
        self.assertEqual(original.read_bytes(), previous)
        self.assertFalse((original.parent / "sizing_comparison.json").exists())

    @unittest.skipUnless(importlib.util.find_spec("numba"), "Install .[indicators] for batched parity")
    def test_composite_batched_matches_every_sql_lookback_and_excludes_partial_history(self):
        config = replace(self.config, strategy="composite_momentum", lookback_months=[3, 6, 12])
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            catalog.connection.execute(
                "CREATE TEMP TABLE changed_prices AS SELECT * REPLACE ("
                "CASE WHEN ticker='AAPL' AND date<DATE '2019-01-01' THEN closeadj/2 "
                "ELSE closeadj END AS closeadj) "
                "FROM stocks WHERE NOT (ticker='OLD' AND date=DATE '2018-05-10')"
            )
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW stocks AS SELECT * FROM changed_prices")
            market = CatalogMarket(catalog, config)
            first, second = date(2019, 2, 28), date(2019, 5, 31)
            sql_signal = CompositeMomentumSignal(config)
            self.assertEqual([item.ticker for item in sql_signal.candidates(market, first)], ["AAPL"])
            self.assertEqual(len(sql_signal.candidates(market, second)), 2)
            backends = ["batched_cpu"]
            if os.getenv("NUMBA_ENABLE_CUDASIM") == "1" and importlib.util.find_spec("numba_cuda"):
                backends.append("cuda")
            for backend in backends:
                with self.subTest(backend=backend):
                    signal = CompositeMomentumSignal(replace(config, indicator_backend=backend), market)
                    for day in (first, second):
                        observations = {item.ticker: scores for item, scores in signal._candidate_scores(market, day)}
                        expected = {item.ticker: scores for item, scores in sql_signal._candidate_scores(market, day)}
                        self.assertEqual(observations.keys(), expected.keys())
                        for ticker, scores in observations.items():
                            for actual, reference in zip(scores, expected[ticker], strict=True):
                                self.assertAlmostEqual(actual, reference, places=13)
                        actual_ranks = [(item.ticker, item.score) for item in signal.candidates(market, day)]
                        expected_ranks = [(item.ticker, item.score) for item in sql_signal.candidates(market, day)]
                        self.assertEqual(actual_ranks, expected_ranks)

    def test_momentum_cli_profiles_are_independent_and_composite_runs_once_per_sizing_mode(self):
        from shiny_alpha.reporting.analysis import load_backtest_report
        from shiny_alpha.reporting.sizing import load_sizing_comparison
        from shiny_alpha.reporting.momentum import MOMENTUM_COMPARISON

        experiments = self.paths.code / "configs/experiments"
        experiments.mkdir(parents=True)
        dates_and_fees = ('start = 2019-03-01\nend = 2019-06-30\n'
                          'fee_config = "configs/brokers/synthetic_zero.toml"\n')
        (experiments / "momentum.toml").write_text(
            '[backtest]\nstrategy = "momentum"\nlookback_months = 6\n' + dates_and_fees, encoding="utf-8",
        )
        (experiments / "composite_momentum.toml").write_text(
            '[backtest]\nstrategy = "composite_momentum"\nlookback_months = [3, 6, 12]\n' + dates_and_fees,
            encoding="utf-8",
        )
        args = ["--project-root", str(self.paths.root), "backtest", RUN_ID, "--universe", "all",
                "--strategy", "composite_momentum", "--allocation", "equal_weight", "--sizing", "both",
                "--no-pdf", "--no-telegram"]
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(args), 0)
        runs = list((self.paths.data / "experiments/backtests" / RUN_ID).glob("*/manifest.json"))
        self.assertEqual(len(runs), 2)
        self.assertEqual(len(stdout.getvalue().splitlines()), 1)
        comparison = load_sizing_comparison(load_backtest_report(runs[0].parent))
        self.assertEqual({report.manifest["configuration"]["sizing_mode"] for report in comparison},
                         {"compound", "fixed_notional"})
        for report in comparison:
            self.assertEqual(report.manifest["configuration"]["lookback_months"], [3, 6, 12])
            self.assertEqual(report.manifest["configuration"]["strategy"], "composite_momentum")
            self.assertFalse((report.folder / MOMENTUM_COMPARISON).exists())
        if importlib.util.find_spec("reportlab"):
            from shiny_alpha.reporting.pdf import create_backtest_pdfs
            documents = dict(create_backtest_pdfs(self.paths, RUN_ID, runs[0].parent.name, emit=lambda _: None))
            self.assertEqual(set(documents), {"backtest_compound.pdf", "backtest_fixed_notional.pdf",
                                             "backtest_compound_trades.pdf", "backtest_fixed_notional_trades.pdf",
                                             "backtest_timing.pdf"})

        args[args.index("composite_momentum")] = "momentum"
        args[args.index("both")] = "compound"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)
        new_run, = set(runs[0].parent.parent.glob("*/manifest.json")) - set(runs)
        config = load_backtest_report(new_run.parent).manifest["configuration"]
        self.assertEqual((config["strategy"], config["lookback_months"]), ("momentum", 6))

    def test_month_end_anchors_use_complete_months_even_when_month_ends_on_weekend(self):
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            market = CatalogMarket(catalog, self.config)
            candidates = MomentumSignal(self.config).candidates(market, date(2019, 6, 28))
            expected = catalog.connection.execute(
                "SELECT MAX(closeadj) FILTER(WHERE date=DATE '2019-05-31') / "
                "MAX(closeadj) FILTER(WHERE date=DATE '2018-06-29') - 1 FROM stocks WHERE ticker='AAPL'"
            ).fetchone()[0]
            actual = next(item.score for item in candidates if item.ticker == "AAPL")
            self.assertAlmostEqual(actual, expected)

    def test_adjusted_close_review_is_shared_by_bars_and_signals(self):
        review = self.paths.code / "configs/data/action_reviews.toml"
        review.parent.mkdir(parents=True)
        day = date(2019, 3, 4)
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            connection = catalog.connection
            source = connection.execute(
                "SELECT closeunadj FROM stocks WHERE ticker='AAPL' AND date=?", [day],
            ).fetchone()[0]
            bad_close = source - 0.06
            review.write_text(
                'version = 1\nprovider = "sharadar_direct"\n[[adjusted_close_corrections]]\n'
                'security_id = "00123"\n'
                f'date = {day}\nsource_closeadj = {bad_close}\nverified_close = {source}\n'
                'reason = "Synthetic discrepancy"\nevidence = ["https://example.com/source"]\n',
                encoding="utf-8",
            )
            connection.execute(
                "CREATE TEMP TABLE changed_prices AS SELECT * REPLACE "
                "(CASE WHEN ticker='AAPL' AND date=? THEN ? ELSE closeadj END AS closeadj) FROM stocks",
                [day, bad_close],
            )
            connection.execute("CREATE OR REPLACE TEMP VIEW stocks AS SELECT * FROM changed_prices")
            market = CatalogMarket(catalog, self.config)
            bar = market.bars(day, ["AAPL"])["AAPL"]
            self.assertEqual((bar.closeadj, bar.close, bar.closeunadj), (source, source, source))
            self.assertEqual(market.adjusted_close_reviews[0].security_id, "00123")
            adjusted = [row[5] for row in market.indicator_history(day, day, momentum=True) if row[1] == "AAPL"]
            self.assertEqual(adjusted, [source])
            prior = market.bars(market.previous_session(day), ["AAPL"])["AAPL"]
            point, = market.returns_window(day, ["AAPL"], 1)
            self.assertAlmostEqual(point["return"], source / prior.closeadj - 1)
            stored = connection.execute(
                "SELECT closeadj FROM stocks WHERE ticker='AAPL' AND date=?", [day],
            ).fetchone()[0]
            self.assertEqual(stored, bad_close)
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            catalog.connection.execute(
                "CREATE TEMP TABLE changed_prices AS SELECT * REPLACE "
                "(CASE WHEN ticker='AAPL' AND date=? THEN ? ELSE closeadj END AS closeadj) FROM stocks",
                [day, source - 0.03],
            )
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW stocks AS SELECT * FROM changed_prices")
            with self.assertRaisesRegex(BacktestDataError, "Source adjusted close changed for AAPL"):
                CatalogMarket(catalog, self.config)

    def test_backtest_reader_uses_the_same_alias_and_routes_actions_to_the_price_label(self):
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            catalog.connection.execute(
                "CREATE TEMP TABLE alternate_metadata AS "
                "SELECT * REPLACE(CASE WHEN ticker='OLD' THEN 'OLD1' ELSE ticker END AS ticker) FROM tickers "
                "UNION ALL SELECT * REPLACE('SF2' AS \"table\") FROM tickers WHERE ticker='OLD'"
            )
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW tickers AS SELECT * FROM alternate_metadata")
            catalog.connection.execute("CREATE TEMP TABLE alternate_actions AS SELECT ticker,date,action,value,contraticker,contraname FROM actions")
            catalog.connection.execute("INSERT INTO alternate_actions(ticker,date,action,value,contraticker) VALUES ('OLD1',DATE '2019-03-01','tickerchangefrom',NULL,'OLD'), ('OLD1',DATE '2019-03-01','dividend',1,NULL)")
            catalog.connection.execute("CREATE OR REPLACE TEMP VIEW actions AS SELECT * FROM alternate_actions")
            market = CatalogMarket(catalog, self.config)
            self.assertEqual(market.security_id("OLD"), "00456")
            candidates = MomentumSignal(self.config).candidates(market, date(2019, 2, 28))
            self.assertIn("OLD", {item.ticker for item in candidates})
            events = market.actions(date(2019, 2, 28), date(2019, 3, 1), ["OLD"])
            dividend = next(item for item in events if item.action == "dividend")
            self.assertEqual(dividend.ticker, "OLD")

    def test_reviewed_action_alias_uses_issuer_identity_and_reconciles_duplicate_rows(self):
        review = self.paths.code / "configs/data/action_reviews.toml"
        review.parent.mkdir(parents=True)
        review.write_text(
            'version = 1\nprovider = "sharadar_direct"\n[[action_aliases]]\n'
            'security_id = "00456"\nsource_ticker = "LEGACY"\nissuer_name = "Synthetic issuer"\n'
            'reason = "Same synthetic share class"\nevidence = ["https://example.com/identity"]\n',
            encoding="utf-8",
        )
        with ResearchCatalog(self.paths, self.catalog, "512MB", 1) as catalog:
            c = catalog.connection
            c.execute("CREATE TEMP TABLE source_actions AS "
                      "SELECT ticker,date,action,name,value,contraticker,contraname FROM actions")
            c.execute("CREATE OR REPLACE TEMP VIEW actions AS SELECT * FROM source_actions")
            c.execute("INSERT INTO source_actions VALUES "
                      "('LEGACY', DATE '2019-03-01', 'dividend', 'Synthetic issuer', 0.075, NULL, NULL), "
                      "('LEGACY', DATE '2019-03-01', 'dividend', 'Other issuer', 7, NULL, NULL), "
                      "('LEGACY', DATE '2019-03-04', 'dividend', 'Synthetic issuer', 0.10, NULL, NULL)")
            market = CatalogMarket(catalog, self.config)
            after, through = date(2019, 2, 28), date(2019, 3, 1)
            event, = market.actions(after, through, {"OLD"})
            self.assertEqual((event.ticker, event.action, event.value), ("OLD", "dividend", 0.075))
            self.assertEqual(market.actions(after, through, {"AAPL"}), [])
            c.execute("INSERT INTO source_actions VALUES "
                      "('OLD', DATE '2019-03-01', 'dividend', 'Synthetic issuer', 0.075, NULL, NULL)")
            self.assertEqual(market.actions(after, through, {"OLD"}), [event])
            c.execute("UPDATE source_actions SET value=0.10 WHERE ticker='OLD'")
            with self.assertRaisesRegex(BacktestDataError, "Conflicting corporate actions"):
                market.actions(after, through, {"OLD"})

    def test_same_signal_can_use_a_different_allocator_without_engine_changes(self):
        equal_path = run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None, generate_pdf=False)
        inverse_path = run_backtest(self.paths, RUN_ID, replace(self.config, allocation="inverse_volatility"), emit=lambda line: None, generate_pdf=False)
        self.assertEqual(json.loads(inverse_path.read_text())["status"], "complete")
        def first_weights(path):
            with (path.parent / "targets.csv").open(newline="") as source:
                rows = list(csv.DictReader(source))
            first = rows[0]["decision_date"]
            return {row["ticker"]: float(row["weight"]) for row in rows if row["decision_date"] == first}
        self.assertEqual(first_weights(equal_path), {"AAPL": 0.5, "OLD": 0.5})
        self.assertNotEqual(first_weights(equal_path), first_weights(inverse_path))

    def test_failed_latest_research_check_blocks_performance_publication(self):
        report = json.loads(self.checks.read_text())
        report["status"] = "failed"
        write_json(self.checks, report)
        path = run_backtest(self.paths, RUN_ID, self.config, emit=lambda line: None, generate_pdf=False)
        result = json.loads(path.read_text())
        self.assertEqual(result["status"], "failed")
        self.assertFalse((path.parent / "metrics.json").exists())

    def test_cli_backtest_is_offline_and_does_not_read_env(self):
        (self.paths.code / ".env").write_text("invalid env syntax")
        config = self.paths.code / "synthetic.toml"
        config.write_text('[backtest]\nstart=2019-03-01\nend=2019-04-01\nholdings=2\nmax_weight=1\n'
                          'memory_limit="512MB"\nthreads=1\nfee_config="configs/brokers/synthetic_zero.toml"\n')
        with contextlib.redirect_stdout(io.StringIO()), patch(
            "shiny_alpha.interfaces.cli.SharadarClient", side_effect=AssertionError("No provider access")
        ):
            result = main(["--project-root", str(self.paths.root), "backtest", RUN_ID, "--experiment", str(config),
                           "--universe", "all", "--strategy", "momentum", "--allocation", "equal_weight", "--no-pdf", "--no-dashboard"])
        self.assertEqual(result, 0)


if __name__ == "__main__":
    unittest.main()

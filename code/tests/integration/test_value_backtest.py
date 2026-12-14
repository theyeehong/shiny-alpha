from contextlib import redirect_stdout
from dataclasses import replace
from datetime import date
import importlib.util
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.data.fred_pipeline import fred_pipeline
from shiny_alpha.data.normalization import normalize_snapshot
from shiny_alpha.data.storage.catalog import ResearchCatalog, build_catalog
from shiny_alpha.data.validation import audit_snapshot
from shiny_alpha.execution.frozen import freeze_strategy
from shiny_alpha.interfaces.cli import main
from shiny_alpha.reporting.analysis import load_backtest_report, select_backtest
from shiny_alpha.research.readiness import research_check
from shiny_alpha.signals.value import ValueSignal
from tests.fixtures.backtest_snapshot import prepare_backtest
from tests.fixtures.snapshot import RUN_ID, payloads, replace_table
from tests.integration.test_macro_backtest import RisingFred


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research]")
class ValueBacktestTests(unittest.TestCase):
    def test_value_signal_and_quarterly_cli_with_ridge(self):
        with tempfile.TemporaryDirectory() as work:
            quiet = lambda _: None
            membership = [[quarter, "historical", ticker]
                          for quarter in ("2018-12-31", "2019-03-31", "2019-06-30")
                          for ticker in ("AAPL", "OLD")]
            paths, _, _, _, config = prepare_backtest(Path(work), sp500_rows=membership,
                                                       sectors=("Technology", "Utilities"))
            raw = paths.raw / "sharadar/snapshots" / RUN_ID
            descriptions, fields = payloads(all_tables=True)["descriptions"]
            fields = [row for row in fields if row[:2] != ["daily", "marketcap"]]
            fields.extend([["daily", "marketcap", "N", "USD millions"],
                           ["fundamentals", "netinccmnusd", "N", "USD"]])
            replace_table(raw, "descriptions", descriptions, fields)
            tickers = [
                ["stocks", "00123", "AAPL", "N", "2018-01-01", "2020-06-30", "Domestic Common Stock", "Technology"],
                ["stocks", "00456", "OLD", "Y", "2018-01-01", "2020-06-30", "Domestic Common Stock", "Utilities"],
                ["SF1", "00123", "AP-OLD", "N", "2018-01-01", "2020-06-30", "Domestic Common Stock", "Technology"],
                ["SF1", "00456", "OLD", "Y", "2018-01-01", "2020-06-30", "Domestic Common Stock", "Utilities"],
            ]
            replace_table(raw, "tickers",
                          ["table", "permaticker", "ticker", "isdelisted", "firstpricedate", "lastpricedate",
                           "category", "sector"], tickers)
            replace_table(raw, "fundamentals", ["ticker", "dimension", "date", "reportperiod", "netinccmnusd"], [
                ["AP-OLD", "ART", "2019-02-01", "2018-12-31", 100_000_000],
                ["AP-OLD", "ART", "2019-03-29", "2018-12-31", -5_000_000],
                ["AP-OLD", "ART", "2019-06-18", "2019-03-31", 300_000_000],
                ["AP-OLD", "ART", "2019-07-01", "2019-03-31", 999_000_000],
                ["OLD", "ART", "2019-02-04", "2018-12-31", 40_000_000],
                ["OLD", "ART", "2019-06-26", "2019-03-31", 200_000_000],
                ["OLD", "MRT", "2019-03-28", "2018-12-31", 900_000_000],
            ])
            cap_days = ("2019-03-29", "2019-04-01", "2019-06-28")
            caps = [[ticker, day, 1000] for day in cap_days for ticker in ("AP-OLD", "OLD")]
            caps.append(["AP-OLD", "2019-04-02", 2000])
            replace_table(raw, "daily", ["ticker", "date", "marketcap"], caps)
            audit_snapshot(paths, RUN_ID, emit=quiet)
            normalize_snapshot(paths, RUN_ID, "512MB", 1, emit=quiet)
            catalog_path = build_catalog(paths, RUN_ID, emit=quiet)
            research_check(paths, RUN_ID, verify_hashes=True, memory_limit="512MB", threads=1, emit=quiet)

            config = replace(config, strategy="value", rebalance="quarterly", holdings=1)
            with ResearchCatalog(paths, catalog_path, "512MB", 1) as catalog:
                market = CatalogMarket(catalog, config)
                candidates = ValueSignal(config).candidates
                self.assertEqual([(item.ticker, item.score) for item in candidates(market, date(2019, 3, 29))],
                                 [("AAPL", .1), ("OLD", .04)])
                self.assertEqual([item.ticker for item in candidates(market, date(2019, 4, 1))], ["OLD"])
                self.assertFalse(candidates(market, date(2019, 4, 2)))
                self.assertEqual([(item.ticker, item.score) for item in candidates(market, date(2019, 6, 28))],
                                 [("AAPL", .3), ("OLD", .2)])
                self.assertFalse(ValueSignal(replace(config, value_max_filing_age_days=1))
                                 .candidates(market, date(2019, 6, 28)))

            fred = fred_pipeline(paths, client=RisingFred(), as_of=date(2019, 7, 15), emit=quiet)
            actual = Path(__file__).resolve().parents[2] / "configs/experiments/value.toml"
            profile = paths.code / actual.relative_to(actual.parents[2])
            profile.parent.mkdir(parents=True)
            profile.write_text(actual.read_text().replace("holdings = 5", "holdings = 1").replace(
                "configs/brokers/moomoo_malaysia.toml", config.fee_config), encoding="utf-8")
            args = ["--project-root", str(paths.root), "backtest", RUN_ID, "--strategy", "value",
                    "--universe", "sp500", "--allocation", "equal_weight",
                    "--start", "2019-03-01", "--end", "2019-07-02", "--fred-snapshot", fred.parent.name,
                    "--memory-limit", "512MB", "--threads", "1", "--no-pdf", "--no-telegram"]
            with redirect_stdout(StringIO()) as captured:
                self.assertEqual(main(args), 0, captured.getvalue())
            report = load_backtest_report(select_backtest(paths, RUN_ID, "latest"))
            self.assertEqual(report.manifest["accounting"]["status"], "passed")
            self.assertTrue({"fundamentals", "daily", "sp500"} <= set(report.manifest["input_tables"]))
            self.assertEqual(report.manifest["configuration"]["macro_regime"], "ridge")
            self.assertEqual([row["decision_date"] for row in report.targets], [date(2019, 3, 29), date(2019, 6, 28)])
            self.assertEqual([row["execution_date"] for row in report.targets], [date(2019, 4, 1), date(2019, 7, 1)])
            self.assertEqual([(row["ticker"], float(row["score"])) for row in report.targets], [("OLD", .04), ("OLD", .2)])
            profile = freeze_strategy(paths, "value-v1", str(report.folder))
            saved = json.loads(profile.read_text())["configuration"]
            self.assertEqual(saved["value_max_filing_age_days"], 180)
            self.assertEqual(saved["macro_regime"], "ridge")
            self.assertNotIn("lookback_months", saved)

"""Identity reconciliation must use evidence, preserve rows and reject uncertainty."""

from datetime import date
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shiny_alpha.backtest.market import CatalogMarket
from shiny_alpha.data.security_master import create_equity_identity_map
from shiny_alpha.data.storage.engine import duckdb_module


COLUMNS = {"ticker", "table", "permaticker", "category", "isdelisted", "firstpricedate", "lastpricedate"}


@unittest.skipUnless(importlib.util.find_spec("duckdb"), "Install .[research] for identity tests")
class SecurityMasterTests(unittest.TestCase):
    def setUp(self):
        self.connection = duckdb_module().connect()
        self.addCleanup(self.connection.close)
        self.connection.execute('CREATE TABLE tickers (ticker VARCHAR,"table" VARCHAR,permaticker VARCHAR,category VARCHAR,isdelisted BOOLEAN,firstpricedate DATE,lastpricedate DATE)')
        self.connection.execute("CREATE TABLE stocks(ticker VARCHAR,date DATE)")
        self.connection.execute("CREATE TABLE actions(ticker VARCHAR,action VARCHAR,contraticker VARCHAR)")
        self.connection.execute("INSERT INTO tickers VALUES ('OLD1','SEP','00123','Domestic Common Stock',true,DATE '2010-01-01',DATE '2020-01-01'), ('OLD','SF2','00123','Domestic Common Stock',true,DATE '2010-01-01',DATE '2020-01-01')")
        self.connection.execute("INSERT INTO stocks VALUES ('OLD',DATE '2015-01-01'),('OLD',DATE '2019-01-01')")
        self.connection.execute("INSERT INTO actions VALUES ('OLD1','tickerchangefrom','OLD')")

    def test_confirmed_alias_uses_the_equity_id_and_preserves_price_labels(self):
        views = create_equity_identity_map(self.connection, COLUMNS)
        row = self.connection.execute("SELECT ticker,metadata_ticker,security_id,mapping_method FROM equity_metadata WHERE ticker='OLD'").fetchone()
        self.assertEqual(row, ("OLD", "OLD1", "00123", "permanent_id_and_ticker_change"))
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM stocks WHERE ticker='OLD'").fetchone()[0], 2)
        self.assertEqual(self.connection.execute(f'SELECT COUNT(*) FROM "{views.collisions}"').fetchone()[0], 0)

    def test_action_batches_preserve_aliases_and_the_requested_date_window(self):
        self.connection.execute("ALTER TABLE actions ADD COLUMN date DATE DEFAULT DATE '2019-01-01'")
        self.connection.execute("ALTER TABLE actions ADD COLUMN value DOUBLE")
        self.connection.execute("ALTER TABLE actions ADD COLUMN _partition_year INTEGER DEFAULT 2019")
        self.connection.execute(
            "INSERT INTO actions VALUES ('OLD1','split',NULL,DATE '2019-12-31',2,2019), "
            "('OLD','dividend',NULL,DATE '2020-01-02',1.5,2020), "
            "('OLD1','split',NULL,DATE '2020-01-03',3,2020)"
        )
        create_equity_identity_map(self.connection, COLUMNS, name="bt_metadata")
        market = CatalogMarket.__new__(CatalogMarket)
        market.connection = self.connection
        market.catalog = SimpleNamespace(types={"actions": {"ticker", "date", "action", "value", "contraticker"}})
        market._year_partitioned = {"actions"}
        after, through = date(2019, 12, 30), date(2020, 1, 2)
        expected = market._source_action_rows(after, through, ["OLD"])
        self.assertEqual([(row[0], row[1], row[2]) for row in expected],
                         [("OLD", date(2019, 12, 31), "split"), ("OLD", through, "dividend")])
        with patch.object(market, "_query_source_action_rows", wraps=market._query_source_action_rows) as query:
            with market.batch_action_reads():
                self.assertEqual(market._source_action_rows(after, through, ["OLD"]), expected)
                self.assertEqual(market._source_action_rows(date(2019, 12, 31), through, ["OLD"]), expected[1:])
                self.assertEqual(query.call_count, 2)
            self.assertEqual(market._source_action_rows(after, through, ["OLD"]), expected)
            self.assertEqual(query.call_count, 3)

    def test_insider_only_identity_is_not_accepted_without_equity_reference(self):
        self.connection.execute('DELETE FROM tickers WHERE "table"=\'SEP\'')
        create_equity_identity_map(self.connection, COLUMNS)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM equity_metadata WHERE ticker='OLD'").fetchone()[0], 0)

    def test_a_name_or_suffix_is_not_enough_without_a_ticker_change_event(self):
        self.connection.execute("DELETE FROM actions")
        create_equity_identity_map(self.connection, COLUMNS)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM equity_metadata WHERE ticker='OLD'").fetchone()[0], 0)

    def test_recycled_symbol_with_incompatible_price_dates_is_not_linked(self):
        self.connection.execute('UPDATE tickers SET firstpricedate=DATE \'2018-01-01\' WHERE "table"=\'SEP\'')
        create_equity_identity_map(self.connection, COLUMNS)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM equity_metadata WHERE ticker='OLD'").fetchone()[0], 0)

    def test_existing_canonical_prices_require_explicit_history_consolidation(self):
        self.connection.execute("INSERT INTO stocks VALUES ('OLD1',DATE '2020-01-01')")
        create_equity_identity_map(self.connection, COLUMNS)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM equity_metadata WHERE ticker='OLD'").fetchone()[0], 0)

    def test_multiple_equity_ids_for_an_old_symbol_are_not_guessed(self):
        self.connection.execute("INSERT INTO tickers VALUES ('OTHER','SEP','00999','Domestic Common Stock',true,DATE '2010-01-01',DATE '2020-01-01'), ('OLD','SF1','00999','Domestic Common Stock',true,DATE '2010-01-01',DATE '2020-01-01')")
        self.connection.execute("INSERT INTO actions VALUES ('OTHER','tickerchangefrom','OLD')")
        create_equity_identity_map(self.connection, COLUMNS)
        self.assertEqual(self.connection.execute("SELECT COUNT(*) FROM equity_metadata WHERE ticker='OLD'").fetchone()[0], 0)

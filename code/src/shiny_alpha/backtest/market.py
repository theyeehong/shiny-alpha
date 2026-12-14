"""Past-only features plus small monthly caches for held/candidate execution bars."""

from bisect import bisect_right
from calendar import monthrange
from contextlib import contextmanager
from datetime import date, timedelta
from functools import cached_property
import json
import math
from operator import itemgetter

from shiny_alpha.backtest.models import Action, Bar, BacktestDataError
from shiny_alpha.data.security_master import create_equity_identity_map
from shiny_alpha.data.storage.engine import literal
from shiny_alpha.strategies.rebalance import is_month_end_close, month_end_shift, session_on_or_before, shift_months
from shiny_alpha.universe.eligibility import category_predicate
from shiny_alpha.execution.action_reviews import load_action_alias_reviews, load_action_reviews, load_adjusted_close_reviews
from shiny_alpha.execution.settlement_reviews import load_settlement_reviews, apply_settlement_reviews
from shiny_alpha.execution.fx import FXBook


class CatalogMarket:
    price_table = 'stocks'
    action_aliases = ()
    _year_partitioned = frozenset()
    _action_batches = None
    def __init__(self, catalog, config, *, action_reviews=None, settlement_reviews=None, fx=None):
        self.catalog, self.connection, self.config = catalog, catalog.connection, config
        self.action_review_path = (catalog.paths.code / "configs/data/action_reviews.toml"
                                   if hasattr(catalog, "paths") else None)
        self.action_reviews = (load_action_reviews(self.action_review_path) if self.action_review_path else []) if action_reviews is None else action_reviews
        self.settlement_review_path = catalog.paths.code/'configs/data/settlement_reviews.toml' if hasattr(catalog,'paths') else None
        self.settlement_reviews = load_settlement_reviews(self.settlement_review_path) if settlement_reviews is None else settlement_reviews
        self.fx_path = catalog.paths.data/'reference/fx_usd.csv' if hasattr(catalog,'paths') else None
        self.fx = FXBook.load(self.fx_path) if fx is None else fx
        required = {"ticker", "date", "open", "close", "closeadj", "closeunadj", "volume"}
        for table in ("stocks", "funds"):
            if not required <= set(catalog.types.get(table, {})):
                raise BacktestDataError(f"Missing backtest price fields in {table}.")
        # The normalized manifest describes provider columns. Detect Hive partition
        # columns on the registered views so unpartitioned catalogs work too.
        partitions = ["stocks", "actions"]
        if config.strategy == "value":
            partitions.extend(table for table in ("fundamentals", "daily") if table in catalog.types)
        self._year_partitioned = {
            table for table in partitions
            if any(row[0] == "_partition_year" for row in self.connection.execute(f"DESCRIBE {table}").fetchall())
        }
        if not {"ticker", "permaticker", "table"} <= set(catalog.types.get("tickers", {})):
            raise BacktestDataError("Security metadata is missing.")
        has_category = "category" in catalog.types["tickers"]
        if config.category_terms and not has_category:
            raise BacktestDataError("Instrument categories are missing. Review the source metadata before changing category_terms.")
        identities = create_equity_identity_map(self.connection, set(catalog.types["tickers"]), name="bt_metadata")
        if self.connection.execute("SELECT COUNT(*) FROM bt_metadata WHERE identities<>1").fetchone()[0]:
            raise BacktestDataError("Ambiguous permanent security IDs; resolve the research-check errors.")
        if config.category_terms and self.connection.execute("SELECT COUNT(*) FROM bt_metadata WHERE categories>1").fetchone()[0]:
            raise BacktestDataError("Conflicting instrument classifications for an equity identity; review metadata.")
        if self.connection.execute(f'SELECT COUNT(*) FROM "{identities.collisions}"').fetchone()[0]:
            raise BacktestDataError("Multiple priced labels share an identity; explicit history consolidation is required.")
        self.securities = {ticker: security for ticker, security in self.connection.execute(
            "SELECT ticker, security_id FROM bt_metadata").fetchall()}
        self.source_security_ids = {label: security for ticker, canonical, security in self.connection.execute(
            "SELECT ticker,metadata_ticker,security_id FROM bt_metadata").fetchall()
            for label in {ticker, canonical}}
        priced = self.connection.execute(
            f'SELECT m.metadata_ticker,m.ticker FROM bt_metadata m JOIN "{identities.price_coverage}" p USING(ticker) WHERE m.identities=1'
        ).fetchall()
        self._execution_tickers = dict(priced)
        self.adjusted_close_reviews = self._apply_adjusted_close_reviews()
        self.action_aliases = load_action_alias_reviews(self.action_review_path) if self.action_review_path else []
        self._action_aliases_by_ticker = {}
        for review in self.action_aliases:
            execution_ticker = next((ticker for _, ticker in priced if self.securities[ticker] == review.security_id), None)
            if execution_ticker is None:
                continue
            existing = self.source_security_ids.get(review.source_ticker)
            if existing not in {None, review.security_id}:
                raise BacktestDataError(f"Reviewed source action label {review.source_ticker} now maps to "
                                        "a different security ID. Review the alias before applying it.")
            if review.source_ticker == execution_ticker or self._execution_tickers.get(review.source_ticker) == execution_ticker:
                continue
            self._action_aliases_by_ticker.setdefault(execution_ticker, []).append(review)
        self.benchmark = {}
        for record in self.connection.execute(
            "SELECT ticker,date,open,close,closeadj,closeunadj,volume FROM funds "
            "WHERE ticker=? AND date<=? ORDER BY date", [config.benchmark, config.end + timedelta(days=45)]
        ).fetchall():
            bar = Bar(*record)
            self.benchmark[bar.date] = bar
        self.sessions = sorted(self.benchmark)
        self.dates = [day for day in self.sessions if config.start <= day <= config.end]
        if len(self.dates) < 2 or self.sessions.index(self.dates[0]) < 1:
            raise BacktestDataError("Need benchmark history before start and at least two sessions in the backtest period.")
        for day in self.dates:
            bar = self.benchmark[day]
            if not bar.closeadj or not math.isfinite(bar.closeadj) or bar.closeadj <= 0:
                raise BacktestDataError(f"Unusable benchmark adjusted close on {day}.")
        self.connection.execute("CREATE TEMP TABLE bt_calendar (date DATE PRIMARY KEY)")
        self.connection.executemany("INSERT INTO bt_calendar VALUES (?)", [(day,) for day in self.sessions])
        self._month = None
        self._cached_tickers = set()
        self._bars = {}

    def security_id(self, ticker):
        if ticker not in self.securities:
            raise BacktestDataError(f"No unambiguous equity identity for {ticker}.")
        return self.securities[ticker]

    def previous_session(self, day):
        index = self.sessions.index(day)
        if index == 0:
            raise BacktestDataError("No prior benchmark session.")
        return self.sessions[index - 1]

    def next_session(self, day):
        index = bisect_right(self.sessions, day)
        return self.sessions[index] if index < len(self.sessions) else None

    def bars(self, day, tickers):
        month = (day.year, day.month)
        if month != self._month:
            self._month, self._cached_tickers, self._bars = month, set(), {}
        missing = sorted(set(tickers) - self._cached_tickers)
        if missing:
            first, last = day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1])
            placeholders = ",".join("?" for _ in missing)
            partition = (" AND (_partition_year=? OR _partition_year IS NULL)"
                         if self.price_table in self._year_partitioned else "")
            parameters = [first, last, *missing]
            if partition:
                parameters.append(day.year)
            rows = self.connection.execute(
                f"SELECT ticker,date,open,close,closeadj,closeunadj,volume FROM {self.price_table} "
                f"WHERE date BETWEEN ? AND ? AND ticker IN ({placeholders}){partition} ORDER BY date,ticker",
                parameters,
            ).fetchall()
            for record in rows:
                bar = Bar(*record)
                self._bars[(bar.date, bar.ticker)] = bar
            self._cached_tickers.update(missing)
        # Prefetched future observations are never exposed by this method.
        return {ticker: self._bars[(day, ticker)] for ticker in tickers if (day, ticker) in self._bars}

    @contextmanager
    def batch_action_reads(self):
        """Cache at most two years of raw actions during equity simulation."""
        previous = self._action_batches
        self._action_batches = {}
        try:
            yield
        finally:
            self._action_batches = previous

    def _query_source_action_rows(self, after, through, tickers=None):
        types = self.catalog.types.get("actions", {})
        if not {"ticker", "date", "action", "value"} <= set(types):
            raise BacktestDataError("Corporate action fields are missing.")
        contra = "a.contraticker" if "contraticker" in types else "CAST(NULL AS VARCHAR)"
        contra_name = "a.contraname" if "contraname" in types else "CAST(NULL AS VARCHAR)"
        query = (
            "WITH labels AS (SELECT ticker,metadata_ticker AS source_ticker FROM bt_metadata UNION ALL "
            "SELECT ticker,ticker FROM bt_metadata WHERE metadata_ticker IS DISTINCT FROM ticker) "
            f"SELECT m.ticker,a.date,a.action,a.value,{contra},{contra_name} FROM actions a "
            "JOIN labels m ON a.ticker=m.source_ticker WHERE a.date>? AND a.date<=?"
        )
        parameters = [after, through]
        if tickers is not None:
            query += " AND m.ticker IN (" + ",".join("?" for _ in tickers) + ")"
            parameters.extend(tickers)
        if "actions" in self._year_partitioned and after < through:
            query += " AND (a._partition_year BETWEEN ? AND ? OR a._partition_year IS NULL)"
            parameters.extend(((after + timedelta(days=1)).year, through.year))
        return self.connection.execute(query + " ORDER BY a.date,a.action,m.ticker", parameters).fetchall()

    def _source_action_rows(self, after, through, tickers):
        batches = self._action_batches
        if batches is None or after >= through:
            return self._query_source_action_rows(after, through, tickers)
        result = []
        names = set(tickers)
        for year in range((after + timedelta(days=1)).year, through.year + 1):
            if year not in batches:
                first = date(year, 1, 1) - timedelta(days=1)
                rows = self._query_source_action_rows(first, date(year, 12, 31))
                if len(batches) == 2:
                    del batches[next(iter(batches))]
                batches[year] = rows
            rows = batches[year]
            left = bisect_right(rows, after, key=itemgetter(1))
            right = bisect_right(rows, through, key=itemgetter(1))
            result.extend(row for row in rows[left:right] if row[0] in names)
        return result

    def actions(self, after, through, tickers):
        tickers = sorted(set(tickers))
        if not tickers:
            return []
        rows = self._source_action_rows(after, through, tickers)
        def action_from_row(row):
            ticker, day, action, value, target, target_name = row
            target = self._execution_tickers.get(target, target) if target not in {None, "N/A", ""} else None
            return Action(ticker, day, action.lower(), value, target, contraname=target_name or "")

        result = [action_from_row(row) for row in rows]
        if len(set(result)) != len(result):
            raise BacktestDataError("Corporate actions collide after symbol alias resolution; review duplicate event records.")
        if self.action_aliases:
            reviewed = [action_from_row(row) for row in self._reviewed_action_rows(after, through, tickers)]
            if reviewed:
                result = self._merge_reviewed_actions(result, reviewed)
        for review in self.action_reviews:
            labels = [ticker for ticker in tickers if self.securities.get(ticker) == review.security_id]
            if not after < review.date <= through or not labels:
                continue
            if len(labels) != 1:
                raise BacktestDataError("A reviewed split maps to multiple execution labels.")
            ticker = labels[0]
            supplied = [item for item in result if item.ticker == ticker and item.date == review.date and item.action == "split"]
            if supplied:
                ratio = math.prod(item.value for item in supplied if item.value is not None)
                if len([item for item in supplied if item.value is not None]) != len(supplied) or not math.isclose(ratio, review.ratio, rel_tol=1e-7, abs_tol=1e-9):
                    raise BacktestDataError(f"Source split conflicts with reviewed event for {ticker} on {review.date}.")
                continue
            result.append(Action(ticker, review.date, "split", review.ratio,
                reason=f"Reviewed missing source action for permanent identity {review.security_id}: {review.reason} Evidence: {'; '.join(review.evidence)}"))
        result = apply_settlement_reviews(result,self.settlement_reviews,after,through,
            {ticker:self.securities.get(ticker) for ticker in tickers})
        return result

    def _reviewed_action_rows(self, after, through, tickers):
        rows = []
        types = self.catalog.types.get("actions", {})
        contra = "contraticker" if "contraticker" in types else "CAST(NULL AS VARCHAR)"
        contra_name = "contraname" if "contraname" in types else "CAST(NULL AS VARCHAR)"
        for ticker in tickers:
            for review in self._action_aliases_by_ticker.get(ticker, ()):
                if "name" not in types:
                    raise BacktestDataError("Reviewed action ticker aliases require issuer names in the source rows.")
                rows.extend(self.connection.execute(
                    f"SELECT ?,date,action,value,{contra},{contra_name} FROM actions "
                    "WHERE ticker=? AND UPPER(TRIM(name))=? AND date>? AND date<=? ORDER BY date,action",
                    [ticker, review.source_ticker, review.issuer_name, after, through],
                ).fetchall())
        return rows

    @staticmethod
    def _merge_reviewed_actions(direct, reviewed):
        values = {}
        for item in direct:
            key = (item.ticker, item.date, item.action, item.contraticker)
            values.setdefault(key, set()).add(item.value)
        result = list(direct)
        for item in reviewed:
            key = (item.ticker, item.date, item.action, item.contraticker)
            if key not in values:
                result.append(item)
                values[key] = {item.value}
            elif item.value not in values[key]:
                raise BacktestDataError(f"Conflicting corporate actions across ticker labels for {item.ticker} on {item.date}.")
        return result

    def _bounds(self, asof, sessions):
        index = bisect_right(self.sessions, asof) - 1
        if index < sessions:
            raise BacktestDataError("Insufficient benchmark sessions for the requested history window.")
        return self.sessions[index - sessions], self.sessions[index]

    def _apply_adjusted_close_reviews(self):
        if self.action_review_path is None:
            return []
        applied, replacements = [], []
        for review in load_adjusted_close_reviews(self.action_review_path):
            if review.date > self.config.end:
                continue
            rows = self.connection.execute(
                "SELECT p.ticker,p.close,p.closeunadj,p.closeadj FROM stocks p JOIN bt_metadata m USING(ticker) "
                "WHERE m.security_id=? AND p.date=?", [review.security_id, review.date],
            ).fetchall()
            if not rows:
                continue
            if len(rows) != 1:
                raise BacktestDataError(f"Ambiguous stock price for adjusted-close review {review.security_id} on {review.date}.")
            ticker, split_close, raw_close, adjusted = rows[0]
            if split_close != review.verified_close or raw_close != review.verified_close:
                raise BacktestDataError(f"Source raw or split-adjusted close changed for {ticker} on {review.date}. Review the adjusted-close correction.")
            if adjusted == review.verified_close:
                continue
            if adjusted != review.source_closeadj:
                raise BacktestDataError(f"Source adjusted close changed for {ticker} on {review.date}. Review the adjusted-close correction.")
            replacements.append(
                f"WHEN ticker={literal(ticker)} AND date=DATE '{review.date.isoformat()}' THEN {review.verified_close}"
            )
            applied.append(review)
        if applied:
            cases = " ".join(replacements)
            self.connection.execute(
                f"CREATE TEMP VIEW bt_stock_prices AS SELECT * REPLACE "
                f"(CASE {cases} ELSE closeadj END AS closeadj) FROM stocks"
            )
            self.price_table = "bt_stock_prices"
            if "stocks" in self._year_partitioned:
                self._year_partitioned.add(self.price_table)
        return applied

    def returns_window(self, asof, tickers, sessions):
        """One-session adjusted returns on the benchmark calendar, through asof."""
        index = bisect_right(self.sessions, asof) - 1
        if not tickers or index <= 0:
            return []
        first, last = self.sessions[max(0, index - sessions)], self.sessions[index]
        placeholders = ",".join("?" for _ in tickers)
        partition_filter = "AND _partition_year BETWEEN ? AND ?" if self.price_table in self._year_partitioned else ""
        params = [first, last, first, last, *tickers]
        if partition_filter:
            params.extend((first.year, last.year))
        rows = self.connection.execute(f"""
            WITH calendar AS (
                SELECT date, LAG(date) OVER (ORDER BY date) AS previous_session
                FROM bt_calendar WHERE date BETWEEN ? AND ?
            ), lagged AS (
                SELECT ticker, date, previous_session, closeadj,
                       LAG(date) OVER series AS previous_bar,
                       LAG(closeadj) OVER series AS prior
                FROM {self.price_table} JOIN calendar USING(date)
                WHERE date BETWEEN ? AND ? AND ticker IN ({placeholders}) {partition_filter}
                WINDOW series AS (PARTITION BY ticker ORDER BY date)
            )
            SELECT ticker, date, closeadj / prior - 1 AS return
            FROM lagged
            WHERE previous_bar = previous_session
                AND prior > 0 AND closeadj > 0 AND isfinite(prior) AND isfinite(closeadj)
            ORDER BY ticker, date
        """, params).fetchall()
        return [{"ticker": ticker, "date": day, "return": value} for ticker, day, value in rows]

    def momentum_anchors(self, asof, config, *, lookback_months=None):
        months = config.lookback_months if lookback_months is None else lookback_months
        if config.momentum_anchor == "month_end":
            base = asof if is_month_end_close(asof, self.next_session(asof)) else month_end_shift(asof, -1)
            start_anchor = month_end_shift(base, -months)
            end_anchor = month_end_shift(base, -config.skip_months)
        else:
            start_anchor = shift_months(asof, -months)
            end_anchor = shift_months(asof, -config.skip_months)
        start = session_on_or_before(self.sessions, start_anchor)
        end = session_on_or_before(self.sessions, end_anchor)
        if not start < end <= asof:
            raise BacktestDataError("Momentum anchors must be ordered and no later than the decision cutoff.")
        return start, end

    def momentum_features(self, asof, config):
        start, end = self.momentum_anchors(asof, config)
        return self._equity_features(asof, start, end, config)

    def reversal_features(self, asof, config):
        start, end = self._bounds(asof, config.reversal_lookback_sessions)
        return self._equity_features(asof, start, end, config)

    @cached_property
    def _value_columns(self):
        fundamentals = self.catalog.types.get("fundamentals", {})
        daily = self.catalog.types.get("daily", {})
        filing = "date" if "date" in fundamentals else "datekey"
        if not {"ticker", filing, "dimension", "reportperiod", "netinccmnusd"} <= fundamentals.keys():
            raise BacktestDataError("Value requires ART common earnings in USD, a filing date and a fiscal period.")
        if not {"ticker", "date", "marketcap"} <= daily.keys():
            raise BacktestDataError("Value requires the daily market-cap dataset.")
        units = {table: json.loads(raw) for table, raw in self.connection.execute(
            "SELECT table_name, units_json FROM datasets WHERE table_name IN ('daily', 'fundamentals')"
        ).fetchall()}
        earnings_unit = units["fundamentals"].get("netinccmnusd", "").strip().lower()
        cap_unit = units["daily"].get("marketcap", "").strip().lower()
        cap_scale = {"usd": 1, "usd millions": 1_000_000}.get(cap_unit)
        if earnings_unit != "usd" or cap_scale is None:
            raise BacktestDataError("Value requires USD earnings and documented daily market cap in USD or USD millions.")
        return filing, cap_scale

    def value_features(self, asof, config):
        filing, cap_scale = self._value_columns
        earliest = asof - timedelta(days=config.value_max_filing_age_days)
        filing_partition = ("AND f._partition_year BETWEEN ? AND ?" if "fundamentals" in self._year_partitioned else "")
        daily_partition = "AND d._partition_year = ?" if "daily" in self._year_partitioned else ""
        parameters = [earliest, asof]
        if filing_partition:
            parameters.extend((earliest.year, asof.year))
        parameters.append(asof)
        if daily_partition:
            parameters.append(asof.year)
        parameters.append(cap_scale)
        scores = dict(self.connection.execute(f"""
            WITH filing_ids AS (
                SELECT ticker, MIN(permaticker) AS security_id
                FROM tickers WHERE LOWER(TRIM("table")) IN ('sf1', 'fundamentals')
                GROUP BY ticker HAVING COUNT(DISTINCT permaticker) = 1
            ), latest AS (
                SELECT ids.security_id, f.netinccmnusd
                FROM fundamentals f JOIN filing_ids ids USING(ticker)
                WHERE f.dimension = 'ART' AND f.{filing} >= ? AND f.{filing} < ?
                    AND f.reportperiod <= f.{filing} {filing_partition}
                QUALIFY DENSE_RANK() OVER (
                    PARTITION BY ids.security_id ORDER BY f.{filing} DESC, f.reportperiod DESC
                ) = 1
            ), earnings AS (
                SELECT security_id, MIN(netinccmnusd) AS net_income FROM latest
                GROUP BY security_id HAVING COUNT(*) = COUNT(netinccmnusd)
                    AND MIN(netinccmnusd) = MAX(netinccmnusd)
            ), caps AS (
                SELECT ids.security_id, MIN(d.marketcap) AS marketcap
                FROM daily d JOIN filing_ids ids USING(ticker)
                WHERE d.date = ? {daily_partition}
                GROUP BY ids.security_id HAVING COUNT(*) = COUNT(d.marketcap)
                    AND MIN(d.marketcap) = MAX(d.marketcap)
            )
            SELECT security_id, net_income / marketcap / ? AS score
            FROM earnings JOIN caps USING(security_id)
            WHERE net_income > 0 AND marketcap > 0 AND isfinite(net_income) AND isfinite(marketcap)
        """, parameters).fetchall())
        return [{**record, "score": score} for record in self._equity_features(asof, asof, asof, config)
                if (score := scores.get(record["security_id"])) is not None and math.isfinite(score)]

    def _indicator_rows(self, start, end, *, ticker_order=False, momentum=False):
        order = "s.ticker, s.date" if ticker_order else "s.date, s.ticker"
        adjusted = ", s.closeadj" if momentum else ""
        return self.connection.execute(
            f"""
            SELECT s.date, s.ticker, s.close, s.closeunadj, s.volume{adjusted}, m.security_id, m.category
            FROM {self.price_table} s JOIN bt_calendar USING(date) JOIN bt_metadata m USING(ticker)
            WHERE s.date BETWEEN ? AND ?
            ORDER BY {order}
            """, [start, end],
        )

    def indicator_observations(self, start, end):
        """Fetch a bounded price batch; the signal consumes rows in session order."""
        return self._indicator_rows(start, end).fetchall()

    def indicator_history(self, start, end, *, momentum=False):
        """Stream complete histories in ticker order for batched feature preparation."""
        cursor = self._indicator_rows(start, end, ticker_order=True, momentum=momentum)
        while rows := cursor.fetchmany(50_000):
            yield from rows

    def _equity_features(self, asof, start, end, config):
        liq_start, _ = self._bounds(asof, config.liquidity_sessions - 1)
        vol_start, _ = self._bounds(asof, config.volatility_sessions)
        expected = bisect_right(self.sessions, asof) - bisect_right(self.sessions, start) + 1
        category, category_parameters = category_predicate(config.category_terms)
        first = min(start, liq_start, vol_start)
        query = f"""
            WITH observed AS (
                SELECT ticker,date,close,closeadj,closeunadj,volume FROM {self.price_table}
                JOIN bt_calendar USING(date) WHERE date BETWEEN ? AND ?
            ), features AS (
                SELECT ticker,
                    COUNT(*) FILTER(WHERE date>=? AND closeadj>0 AND isfinite(closeadj)) AS history_count,
                    AVG(close*volume) FILTER(WHERE date>=? AND close>0 AND isfinite(close)
                        AND volume>=0 AND isfinite(volume)) AS average_dollar_volume,
                    COUNT(*) FILTER(WHERE date>=? AND close>0 AND isfinite(close)
                        AND volume>=0 AND isfinite(volume)) AS liquidity_count,
                    MAX(closeadj) FILTER(WHERE date=?) AS start_price,
                    MAX(closeadj) FILTER(WHERE date=?) AS end_price,
                    MAX(closeunadj) FILTER(WHERE date=?) AS raw_close
                FROM observed GROUP BY ticker
            ), lagged AS (
                SELECT ticker,date,closeadj,
                    LAG(closeadj) OVER(PARTITION BY ticker ORDER BY date) AS prior
                FROM observed WHERE date>=?
            ), risk AS (
                SELECT ticker,
                    STDDEV_SAMP(CASE WHEN closeadj>0 AND prior>0 AND isfinite(closeadj) AND isfinite(prior) THEN LN(closeadj/prior) END)*SQRT(252) AS volatility,
                    COUNT(*) FILTER(WHERE closeadj>0 AND prior>0 AND isfinite(closeadj) AND isfinite(prior)) AS risk_count
                FROM lagged GROUP BY ticker
            )
            SELECT f.ticker,m.security_id,f.end_price/NULLIF(f.start_price,0)-1 AS score,
                   f.raw_close,r.volatility,f.average_dollar_volume
            FROM features f JOIN risk r USING(ticker) JOIN bt_metadata m USING(ticker)
            WHERE f.history_count=? AND f.liquidity_count=? AND r.risk_count=?
                AND isfinite(f.raw_close) AND f.raw_close>=? AND f.average_dollar_volume>=?
                AND f.start_price>0 AND f.end_price>0 AND isfinite(f.end_price/f.start_price)
                AND r.volatility IS NOT NULL AND """ + category
        rows = self.connection.execute(query, [
            first, asof, start, liq_start, liq_start, start, end, asof, vol_start,
            expected, config.liquidity_sessions, config.volatility_sessions,
            config.min_price, config.min_average_dollar_volume, *category_parameters,
        ]).fetchall()
        names = ("ticker", "security_id", "score", "raw_close", "volatility", "average_dollar_volume")
        return [dict(zip(names, row)) for row in rows]

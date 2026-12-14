"""Conservative reconciliation of price labels to provider equity identities."""

from dataclasses import dataclass

from shiny_alpha.data.storage.engine import identifier


@dataclass(frozen=True)
class EquityIdentityViews:
    mapping: str
    price_coverage: str
    aliases: str
    collisions: str


def create_equity_identity_map(connection, columns: set[str], name="equity_metadata",
                               price_coverage: str | None = None) -> EquityIdentityViews:
    """Keep direct equity records; accept an old price label only with joint evidence.

    An alias requires an exact-symbol SF1/SF2 record sharing an unambiguous equity
    permaticker, an explicit tickerchangefrom link, metadata dates covering every
    observed price, and one priced label per identity. Names/prefixes alone never
    create mappings. Ambiguous or split-label histories remain unresolved.
    """
    if not {"ticker", "table", "permaticker"} <= columns:
        raise ValueError("Equity identity mapping needs ticker, table and permaticker.")
    reference, candidates = name + "_reference", name + "_alias_candidates"
    aliases, collisions = name + "_aliases", name + "_collisions"
    names = name + "_price_names"
    price_coverage = price_coverage or name + "_price_coverage"
    q = identifier
    category = "MIN(category)" if "category" in columns else "CAST(NULL AS VARCHAR)"
    categories = "COUNT(DISTINCT category)" if "category" in columns else "0"
    first = "MIN(firstpricedate)" if "firstpricedate" in columns else "CAST(NULL AS DATE)"
    last = "MAX(lastpricedate)" if "lastpricedate" in columns else "CAST(NULL AS DATE)"
    delisted = "BOOL_OR(isdelisted)" if "isdelisted" in columns else "CAST(NULL AS BOOLEAN)"
    connection.execute(
        f"CREATE TEMP TABLE {q(reference)} AS SELECT ticker, MIN(permaticker) AS security_id, "
        f"COUNT(DISTINCT permaticker) AS identities, {category} AS category, {categories} AS categories, "
        f"{first} AS metadata_first, {last} AS metadata_last, {delisted} AS marked_delisted "
        "FROM tickers WHERE LOWER(TRIM(\"table\")) IN ('stocks','sep') GROUP BY ticker"
    )
    # The research checker can reuse the range aggregation it already calculated.
    if not connection.execute(
        "SELECT COUNT(*) FROM duckdb_tables() WHERE table_name=?", [price_coverage]
    ).fetchone()[0]:
        connection.execute(
            f"CREATE TEMP TABLE {q(price_coverage)} AS SELECT ticker,MIN(date) AS first_price, "
            "MAX(date) AS last_price,COUNT(*) AS observations FROM stocks GROUP BY ticker"
        )
    connection.execute(f"CREATE TEMP VIEW {q(names)} AS SELECT ticker FROM {q(price_coverage)}")
    connection.execute(f"""
        CREATE TEMP TABLE {q(candidates)} AS
        SELECT DISTINCT p.ticker AS price_ticker, e.ticker AS metadata_ticker,
               e.security_id,p.first_price,p.last_price,e.metadata_first,e.metadata_last,
               e.category,e.categories,e.marked_delisted
        FROM {q(price_coverage)} p
        JOIN tickers supporting ON supporting.ticker=p.ticker
        JOIN {q(reference)} e ON e.security_id=supporting.permaticker
        WHERE NOT EXISTS(SELECT 1 FROM {q(reference)} d WHERE d.ticker=p.ticker)
          AND LOWER(TRIM(supporting."table")) IN ('fundamentals','sf1','insiders','sf2')
          AND e.identities=1 AND e.categories<=1
          AND e.metadata_first IS NOT NULL AND e.metadata_last IS NOT NULL
          AND p.first_price>=e.metadata_first AND p.last_price<=e.metadata_last
          AND EXISTS(SELECT 1 FROM actions a WHERE a.ticker=e.ticker
              AND a.contraticker=p.ticker AND LOWER(TRIM(a.action))='tickerchangefrom')
          AND NOT EXISTS(SELECT 1 FROM {q(names)} n JOIN {q(reference)} d ON n.ticker=d.ticker
              WHERE d.security_id=e.security_id)
    """)
    connection.execute(f"""
        CREATE TEMP TABLE {q(aliases)} AS
        SELECT c.* FROM {q(candidates)} c
        JOIN (SELECT price_ticker FROM {q(candidates)} GROUP BY price_ticker
              HAVING COUNT(DISTINCT security_id)=1 AND COUNT(DISTINCT metadata_ticker)=1) single_label
              ON single_label.price_ticker=c.price_ticker
        JOIN (SELECT security_id FROM {q(candidates)} GROUP BY security_id
              HAVING COUNT(DISTINCT price_ticker)=1) single_identity
              ON single_identity.security_id=c.security_id
    """)
    connection.execute(f"""
        CREATE TEMP TABLE {q(name)} AS
        SELECT ticker,security_id,identities,category,categories,metadata_first,metadata_last,marked_delisted,
               ticker AS metadata_ticker,'direct_equity' AS mapping_method FROM {q(reference)}
        UNION ALL
        SELECT price_ticker AS ticker,security_id,1 AS identities,category,categories,
               metadata_first,metadata_last,marked_delisted,metadata_ticker,
               'permanent_id_and_ticker_change' AS mapping_method FROM {q(aliases)}
    """)
    connection.execute(f"""
        CREATE TEMP TABLE {q(collisions)} AS
        SELECT m.security_id,COUNT(DISTINCT p.ticker) AS price_labels
        FROM {q(price_coverage)} p JOIN {q(name)} m ON p.ticker=m.ticker
        WHERE m.identities=1 GROUP BY m.security_id HAVING COUNT(DISTINCT p.ticker)>1
    """)
    return EquityIdentityViews(name, price_coverage, aliases, collisions)

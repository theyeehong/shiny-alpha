# Reading your local database

Place `read_db.py` in `code/`, next to `pyproject.toml`. Use your activated
`venv-linux`; the existing `research` extra supplies DuckDB. No new dependency
or API key is required. Run the examples from `code/`.

## Write your own SQL

Edit the clearly marked `SQL` block near the top of `read_db.py`:

```python
SQL = """
SELECT *
FROM stocks
WHERE ticker = 'AAPL'
  AND date BETWEEN DATE '2024-01-01' AND DATE '2024-12-31'
ORDER BY date DESC
LIMIT 20;
"""
```

Save the file, then run `python read_db.py "$SNAPSHOT_ID"`. It executes your
SQL and displays a table in the terminal. Change the SQL block whenever you
want another query. Joins, CTEs, aggregates, `DESCRIBE stocks;` and `SHOW TABLES;`
work as well. The script displays the first 20 result rows by default; pass
`--limit 100` to display up to 100. Your own SQL `LIMIT` still applies. The
display cap does not make expensive joins or aggregations cheap.

Here are queries you can copy into the SQL block, one at a time:

```sql
SELECT * FROM descriptions LIMIT 20;
SELECT * FROM tickers WHERE ticker = 'AAPL' AND "table" = 'SEP';
SELECT * FROM actions WHERE ticker = 'AAPL' ORDER BY date DESC LIMIT 20;
SELECT * FROM stocks WHERE ticker = 'AAPL' ORDER BY date DESC LIMIT 20;
SELECT ticker, dimension, date, revenue, netinc
FROM fundamentals WHERE ticker = 'AAPL' AND dimension = 'ARQ'
ORDER BY date DESC LIMIT 20;
SELECT * FROM daily WHERE ticker = 'AAPL' ORDER BY date DESC LIMIT 20;
SELECT * FROM events WHERE ticker = 'AAPL' ORDER BY date DESC LIMIT 20;
SELECT * FROM sp500 WHERE action = 'added' ORDER BY date DESC LIMIT 20;
SELECT * FROM funds WHERE ticker = 'SPY' ORDER BY date DESC LIMIT 20;
SELECT * FROM metrics WHERE ticker = 'AAPL' ORDER BY date DESC LIMIT 20;
```

The table and schema commands below remain available as shortcuts. They skip
the editable SQL block. Only these shortcut commands produce JSON; custom SQL
uses the terminal table display.

```bash
SNAPSHOT_ID="20261117T101257Z_b57cef2a"

# Run the SQL block you edited in read_db.py.
python read_db.py "$SNAPSHOT_ID"

# List every available table and its actual column names.
python read_db.py "$SNAPSHOT_ID" --list-tables

# Ten newest matching price rows, with the fields you select.
python read_db.py "$SNAPSHOT_ID" --table stocks --ticker AAPL \
  --start 2024-01-01 --end 2024-12-31 \
  --columns ticker,date,close,closeadj,closeunadj,volume --limit 10

# Inspect the full live schema, units and provider definitions.
python read_db.py "$SNAPSHOT_ID" --schema
python read_db.py "$SNAPSHOT_ID" --table fundamentals --schema

# Preview each of the other tables.
python read_db.py "$SNAPSHOT_ID" --table descriptions --limit 5
python read_db.py "$SNAPSHOT_ID" --table tickers --ticker AAPL
python read_db.py "$SNAPSHOT_ID" --table actions --ticker AAPL
python read_db.py "$SNAPSHOT_ID" --table fundamentals --ticker AAPL --dimension ARQ
python read_db.py "$SNAPSHOT_ID" --table daily --ticker AAPL
python read_db.py "$SNAPSHOT_ID" --table events --ticker AAPL
python read_db.py "$SNAPSHOT_ID" --table sp500 --ticker AAPL
python read_db.py "$SNAPSHOT_ID" --table funds --ticker SPY
python read_db.py "$SNAPSHOT_ID" --table metrics --ticker AAPL

# Optional per-session resources; these do not edit experiment settings.
python read_db.py "$SNAPSHOT_ID" --table stocks --ticker AAPL \
  --memory-limit 8GB --threads 24

# Schema/table shortcuts emit JSON; the catalog location goes to stderr.
python read_db.py "$SNAPSHOT_ID" --schema > schema.json
```

The script selects the snapshot's latest completed normalization and opens its
existing catalog read-only. If that catalog is missing, first run
`shiny-alpha catalog "$SNAPSHOT_ID"`. The catalog contains registrations and
views over Parquet, rather than a second copy of the datasets. Query spill
files may be created under `data/cache/catalog_queries` and are cleaned up
when the context closes. Source archives, normalized data and catalog contents
are not modified. Catalog links use the existing Windows-facing URI formatter;
native WSL paths are used internally.

Each table shortcut returns at most `--limit` rows (default 20, maximum 100000), sorted
by observation date descending when present, then available ticker/dimension/
dictionary/action fields. An unfiltered preview can still scan a large table
to find its newest rows; ticker and date filters reduce the work. Ties within
these sort fields have no guaranteed order. Preview limits are for inspection,
not for obtaining a complete research dataset.

`--start` and `--end` are inclusive and filter `date` (or legacy `datekey`). They
do not filter ticker metadata's `firstpricedate`, `lastpricedate` or a financial
statement's `reportperiod`. Unsupported filters and unknown columns raise an
error. Tickers match exact stored labels: this helper does not map renamed or
delisted aliases to permanent security identities. `--schema` is for schema
inspection, without row filters.

## Reuse in Python or a notebook

Run/import from `code/`, or add that folder to your notebook's Python path.
Every named reader accepts `columns`, `ticker`, `start`, `end`, `dimension` and
`limit`; use only filters that exist in the selected table. All results are
lazy DuckDB relations: fetch them before leaving the `with` block.

To run arbitrary SQL from a notebook, use `query_sql(db, "SELECT ...")` inside
the same context, then `.fetchall()` or `.df()` (with pandas installed).

```python
from read_db import (
    open_db, read_descriptions, read_tickers, read_actions, read_stocks,
    read_fundamentals, read_daily, read_events, read_sp500, read_funds,
    read_metrics, describe_table,
)

snapshot = "20261117T101257Z_b57cef2a"
with open_db(snapshot, memory_limit="8GB", threads=4) as db:
    definitions = read_descriptions(db, limit=5).fetchall()
    identities = read_tickers(db, ticker="AAPL").fetchall()
    actions = read_actions(db, ticker="AAPL").fetchall()
    prices = read_stocks(db, ticker="AAPL", start="2024-01-01",
                         end="2024-12-31", limit=300).fetchall()
    statements = read_fundamentals(db, ticker="AAPL", dimension="ARQ").fetchall()
    daily = read_daily(db, ticker="AAPL").fetchall()
    events = read_events(db, ticker="AAPL").fetchall()
    membership = read_sp500(db, ticker="AAPL").fetchall()
    benchmark = read_funds(db, ticker="SPY").fetchall()
    metrics = read_metrics(db, ticker="AAPL").fetchall()
    columns = describe_table(db, "stocks")

    # Write your own parameterized read query when you need other filters.
    # Identifiers such as the metadata field "table" must be quoted in SQL.
    equity_metadata = db.connection.sql(
        'SELECT ticker, permaticker, isdelisted FROM tickers '
        'WHERE "table" = ? AND ticker = ?', params=["SEP", "AAPL"]
    ).fetchall()

    # Optional DataFrame conversion, if pandas is installed (dashboard includes it).
    # frame = read_stocks(db, ticker="AAPL", limit=100).df()

    # Date-level as-reported cutoff for research, excluding same-day filings.
    from datetime import date
    prior_filings = db.fundamentals_asof(
        date(2024, 5, 1), dimension="ARQ", tickers=["AAPL"]
    ).fetchall()
```

`read_fundamentals` is an exploration query over stored rows. Filtering by a
period end does not establish when investors knew the figures. The existing
`fundamentals_asof` helper uses the filing/date field strictly before the
decision date and accepts ARQ/ARY/ART; it does not reconstruct intraday vendor
availability or every historical vintage. Do not mix AR and MR dimensions in
research without an explicit policy. Likewise, `read_sp500` returns raw rows;
use the platform's historical universe selector to reconstruct membership.

For another installation, pass `project_root="/your/project"` to `open_db`,
use CLI `--project-root`, or set `SHINY_ALPHA_PROJECT_ROOT`. The root contains
both `code/` and `data/`. There is no hardcoded `/mnt` path in the script.

## Column reference

This reference was generated from local snapshot `20261117T101257Z_b57cef2a`,
normalization `20261118T042902Z_3a060e42`, the actual Parquet view schemas and
the supplied `descriptions` dictionary. It includes every observed source
column and normalization column. Use `--schema` to inspect a later snapshot;
the static reference below is not a promise that provider schemas never change.
Provider descriptions are reproduced from your local dataset; blank definitions
are labelled instead of inferred. Units retain source wording and scale: values
were not converted by normalization. Key flags are provider dictionary flags,
not enforced database constraints. Permanent identifiers are stored as text.

Price adjustment fields are distinct: consult their definitions before selecting
signals, fills or marks. Corporate-action `value` has action-dependent meaning;
relationship-marker market caps are not per-share cash proceeds. Current
metadata and `sp500` current rows do not establish historical eligibility.
`metrics` coverage should be inspected before treating it as a historical series.

### descriptions

Provider field definitions. Stored rows in this normalization: 430.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `table` | VARCHAR | text | Yes | The database table which the ticker is featured in. Examples are: SF1 or SEP.	 |
| `indicator` | VARCHAR | text | Yes | Indicator Code |
| `isfilter` | BOOLEAN | Y/N |  | Is Filter? |
| `isprimarykey` | BOOLEAN | Y/N |  | Is Primary Key? |
| `title` | VARCHAR | text |  | Indicator Title |
| `description` | VARCHAR | text |  | Indicator Description |
| `unittype` | VARCHAR | text |  | Indicator Unit Type |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |

### tickers

Security identities, metadata and delisted flags. Stored rows in this normalization: 74,632.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `table` | VARCHAR | text | Yes | The database table which the ticker is featured in. Examples are: SF1 or SEP. |
| `permaticker` | VARCHAR | text | Yes | The permaticker is a unique and unchanging identifier issued by Sharadar for a security in the dataset. Distinct share classes of the same issuer receive distinct permatickers (for example primary and secondary common classes). This field is not included in other tables in order to maximise data scalability in those tables; join from those tables via ticker to TICKERS (filter on the table field as needed; e.g. SEP or SF1). |
| `ticker` | VARCHAR | text | Yes | The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. The ACTIONS table provides a record of historical ticker changes. |
| `name` | VARCHAR | text |  | The name of the security issuer. |
| `exchange` | VARCHAR | text |  | The exchange on which the security's primary listing is held. Examples are: |
| `isdelisted` | BOOLEAN | Y/N |  | Is the security delisted? [Y]es or [N]o. |
| `category` | VARCHAR | text |  | The category of the issuer: Domestic; Canadian or ADR. This field is based on the filing category with the SEC. Domestic firms file form 10; ADRs file form 20 and Canadian firms file form 40. |
| `cusips` | VARCHAR | text |  | A security identifier. Space delimited in the event of multiple identifiers. |
| `siccode` | VARCHAR | text |  | The Standard Industrial Classification (SIC) is a system for classifying industries by a four-digit code; as sourced from SEC filings. More on the SIC system here: https://en.wikipedia.org/wiki/Standard_Industrial_Classification |
| `sicsector` | VARCHAR | text |  | The SIC sector is based on the SIC code and the division tabled here: https://en.wikipedia.org/wiki/Standard_Industrial_Classification |
| `sicindustry` | VARCHAR | text |  | The SIC industry is based on the SIC code and the industry tabled here: https://www.sec.gov/info/edgar/siccodes.htm |
| `figi` | VARCHAR | text |  | The FIGI is a security identifier provided by openfigi.com. There are different types of FIGI; and this indicator represents the Composite FIGI type for US exchanges in the event that this is available in the openfigi.com API; or alternatively the non-composite FIGI type for US exchanges if only this is available. In the event of multiple FIGIs these are space delimited. This indicator is not available for all delisted stocks due to limitations in the openfigi.com API. |
| `famaindustry` | VARCHAR | text |  | Industry classifications based on the SIC code and classifications by Fama and French here: http://mba.tuck.dartmouth.edu/pages/faculty/ken.french/Data_Library/det_48_ind_port.html |
| `sector` | VARCHAR | text |  | A sector classification based on SIC codes in a format which approximates to GICS. |
| `industry` | VARCHAR | text |  | An industry classification based on SIC codes in a format which approximates to GICS. |
| `scalemarketcap` | VARCHAR | text |  | This field is experimental and subject to change. It categorises the company according to it's maximum observed market cap as follows: 1 - Nano <$50m; 2 - Micro < $300m; 3 - Small < $2bn; 4 - Mid <$10bn; 5 - Large < $200bn; 6 - Mega >= $200bn |
| `scalerevenue` | VARCHAR | text |  | This field is experimental and subject to change. It categorises the company according to it's maximum observed annual revenue as follows: 1 - Nano <$50m; 2 - Micro < $300m; 3 - Small < $2bn; 4 - Mid <$10bn; 5 - Large < $200bn; 6 - Mega >= $200bn |
| `relatedtickers` | VARCHAR | text |  | Where related tickers have been identified this field is populated. Related tickers can include the prior ticker before a ticker change; and it includes tickers for alternative share classes. |
| `currency` | VARCHAR | text |  | The company functional reporting currency for the SF1 Fundamentals table or the currency for EOD prices in SEP and SFP. |
| `location` | VARCHAR | text |  | The company location as registered with the Securities and Exchange Commission. |
| `lastupdated` | DATE | date (YYYY-MM-DD) |  | Last Updated represents the last date that this database entry was updated; which is useful to users when updating their local records. |
| `firstadded` | DATE | date (YYYY-MM-DD) |  | The date that the ticker was first added to coverage in the dataset. |
| `firstpricedate` | DATE | date (YYYY-MM-DD) |  | The date of the first price observation available in the dataset for a given ticker (not the listing or IPO date). End-of-day price history starts 1997-12-31. |
| `lastpricedate` | DATE | date (YYYY-MM-DD) |  | The most recent price observation available. |
| `firstquarter` | DATE | date (YYYY-MM-DD) |  | The first financial quarter available in the dataset. |
| `lastquarter` | DATE | date (YYYY-MM-DD) |  | The last financial quarter available in the dataset. |
| `secfilings` | VARCHAR | text |  | The URL pointing to the SEC filings which also contains the Central Index Key (CIK). |
| `companysite` | VARCHAR | text |  | The URL pointing to the company website. |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |

### actions

Corporate actions and relationship markers. Stored rows in this normalization: 722,417.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `date` | DATE | date (YYYY-MM-DD) | Yes | The date of the corporate action. |
| `action` | VARCHAR | text | Yes | The available actions in this field are outlined in the INDICATORS table where the table field equals ACTIONTYPES. |
| `ticker` | VARCHAR | text | Yes | The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. The ACTIONS table provides a record of historical ticker changes. |
| `name` | VARCHAR | text | Yes | The name of the issuer. |
| `value` | DOUBLE | numeric |  | The available values in this field are outlined in the INDICATORS table where the table field equals ACTIONTYPES. |
| `contraticker` | VARCHAR | text | Yes | The contra ticker associated with the action; if applicable. |
| `contraname` | VARCHAR | text | Yes | The name of the contra issuer associated with the contra ticker. |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |
| `_partition_year` | BIGINT |  |  | Storage partition year; not a source financial field. |

### stocks

Equity price observations. Stored rows in this normalization: 45,583,608.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `ticker` | VARCHAR | text | Yes | The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. The ACTIONS table provides a record of historical ticker changes. |
| `date` | DATE | date (YYYY-MM-DD) | Yes | The trade date of the price observations. |
| `open` | DOUBLE | USD/share |  | The official exchange opening price; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. |
| `high` | DOUBLE | USD/share |  | The high share price; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. |
| `low` | DOUBLE | USD/share |  | The low share price; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. |
| `close` | DOUBLE | USD/share |  | The official exchange close price; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. |
| `volume` | DOUBLE | numeric |  | The daily traded volume across all exchanges; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. Includes opening and closing cross volumes if applicable. |
| `closeadj` | DOUBLE | USD/share |  | The official exchange close price; adjusted for stock splits; stock dividends; cash dividends and spinoffs. |
| `closeunadj` | DOUBLE | USD/share |  | The official exchange close price; not adjusted for stock splits; stock dividends; cash dividends or spinoffs. |
| `lastupdated` | DATE | date (YYYY-MM-DD) |  | The last date at which this line item was updated; typically used to filter data to be retrieved for syncing to local records. |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |
| `_partition_year` | BIGINT |  |  | Storage partition year; not a source financial field. |

### fundamentals

Financial statements and financial ratios across dimensions. Stored rows in this normalization: 3,236,580.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `ticker` | VARCHAR | text | Yes | [Entity] The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. The ACTIONS table provides a record of historical ticker changes. |
| `dimension` | VARCHAR | text | Yes | [Entity] The dimension field allows you to take different dimensional views of data over time. ARQ: Quarterly; excluding restatements; MRQ: Quarterly; including restatements; ARY: annual; excluding restatements; MRY: annual; including restatements; ART: trailing-twelve-months; excluding restatements; MRT: trailing-twelve-months; including restatements. |
| `calendardate` | DATE | date (YYYY-MM-DD) |  | [Entity] The Calendar Date represents the normalized [ReportPeriod]. This provides a common date to query for which is necessary due to irregularity in report periods across companies. For example; if the report period is 2015-09-26; the calendar date will be 2015-09-30 for quarterly and trailing-twelve-month dimensions (ARQ;MRQ;ART;MRT); and 2015-12-31 for annual dimensions (ARY;MRY). We also employ offsets in order to maximise comparability of the period across companies. For example consider two companies: one with a quarter ending on 2018-07-24; and the other with a quarter ending on 2018-06-28. A naive normalization process would assign these to differing calendar quarters of 2018-09-30 and 2018-06-30 respectively. However; we assign these both to the 2018-06-30 calendar quarter because this maximises the overlap in the report periods in question and therefore the comparability of this period. |
| `date` | DATE | date (YYYY-MM-DD) | Yes | [Entity] The Date Key represents the SEC filing date for AR dimensions (ARQ;ART;ARY); and the [REPORTPERIOD] for MR dimensions (MRQ;MRT;MRY). In addition; this is the observation date used for [Price] based data such as [MarketCap]; [Price] and [PE]. |
| `reportperiod` | DATE | date (YYYY-MM-DD) | Yes | [Entity] The Report Period represents the end date of the fiscal period. |
| `fiscalperiod` | VARCHAR | text |  | The fiscal period of the report expressed as follows: 2024-Q2; 2024-Q3; 2024-FY etc. Note that companies can have different fiscal periods for the report period due to different year end dates. |
| `lastupdated` | DATE | date (YYYY-MM-DD) |  | [Entity] Last Updated represents the last date that this database entry was updated; which is useful to users when updating their local records. |
| `accoci` | DOUBLE | currency |  | [Balance Sheet] A component of [Equity] representing the accumulated change in equity from transactions and other events and circumstances from non-owner sources; net of tax effect; at period end. Includes foreign currency translation items; certain pension adjustments; unrealized gains and losses on certain investments in debt and equity securities. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `assets` | DOUBLE | currency |  | [Balance Sheet] Sum of the carrying amounts as of the balance sheet date of all assets that are recognized. Major components are [CashnEq]; [Investments];[Intangibles]; [PPNENet];[TaxAssets] and [Receivables]. |
| `assetsavg` | DOUBLE | currency |  | [Metrics] Average asset value for the period used in calculation of [ROE] and [ROA]; derived from [Assets]. |
| `assetsc` | DOUBLE | currency |  | [Balance Sheet] The current portion of [Assets]; reported if a company operates a classified balance sheet that segments current and non-current assets. |
| `assetsnc` | DOUBLE | currency |  | [Balance Sheet] Amount of non-current assets; for companies that operate a classified balance sheet. Calculated as the different between Total Assets [Assets] and Current Assets [AssetsC]. |
| `assetturnover` | DOUBLE | ratio |  | [Metrics] Asset turnover is a measure of a firms operating efficiency; calculated by dividing [Revenue] by [AssetsAVG]. Often a component of DuPont ROE analysis. |
| `bvps` | DOUBLE | currency/share |  | [Metrics] Measures the ratio between [Equity] and [SharesWA] as adjusted by [ShareFactor]. |
| `capex` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCFI] representing the net cash inflow (outflow) associated with the acquisition & disposal of long-lived; physical & intangible assets that are used in the normal conduct of business to produce goods and services and are not intended for resale. Includes cash inflows/outflows to pay for construction of self-constructed assets & software. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `cashneq` | DOUBLE | currency |  | [Balance Sheet] A component of [Assets] representing the amount of currency on hand as well as demand deposits with banks or financial institutions. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `cashnequsd` | DOUBLE | USD |  | [Balance Sheet] [CashnEq] in USD; converted by [FXUSD]. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `cor` | DOUBLE | currency |  | [Income Statement] The aggregate cost of goods produced and sold and services rendered during the reporting period. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `consolinc` | DOUBLE | currency |  | [Income Statement] The portion of profit or loss for the period; net of income taxes; which is attributable to the consolidated entity; before the deduction of [NetIncNCI]. |
| `currentratio` | DOUBLE | ratio |  | [Metrics] The ratio between [AssetsC] and [LiabilitiesC]; for companies that operate a classified balance sheet. |
| `de` | DOUBLE | ratio |  | [Metrics] Measures the ratio between [Liabilities] and [Equity]. |
| `debt` | DOUBLE | currency |  | [Balance Sheet] A component of [Liabilities] representing the total amount of current and non-current debt owed. Includes secured and unsecured bonds issued; commercial paper; notes payable; credit facilities; lines of credit; capital lease obligations; operating lease obligations; and convertible notes. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `debtc` | DOUBLE | currency |  | [Balance Sheet] The current portion of [Debt]; reported if the company operates a classified balance sheet that segments current and non-current liabilities. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `debtnc` | DOUBLE | currency |  | [Balance Sheet] The non-current portion of [Debt] reported if the company operates a classified balance sheet that segments current and non-current liabilities. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `debtusd` | DOUBLE | USD |  | [Balance Sheet] [Debt] in USD; converted by [FXUSD]. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `deferredrev` | DOUBLE | currency |  | [Balance Sheet] A component of [Liabilities] representing the carrying amount of consideration received or receivable on potential earnings that were not recognized as revenue; including sales; license fees; and royalties; but excluding interest income. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `depamor` | DOUBLE | currency |  | [Cash Flow Statement] A component of operating cash flow representing the aggregate net amount of depreciation; amortization; and accretion recognized during an accounting period. As a non-cash item; the net amount is added back to net income when calculating cash provided by or used in operations using the indirect method. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `deposits` | DOUBLE | currency |  | [Balance Sheet] A component of [Liabilities] representing the total of all deposit liabilities held; including foreign and domestic; interest and noninterest bearing. May include demand deposits; saving deposits; Negotiable Order of Withdrawal and time deposits among others. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `divyield` | DOUBLE | ratio |  | [Metrics] Dividend Yield measures the ratio between a company's trailing twelve month [DPS] and its close [Price]; by summing dividends by ExDate; provided in the SHARADAR/ACTIONS table; in the twelve months leading up to the date in the [DateKey] indicator.  Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `dps` | DOUBLE | USD/share |  | [Income Statement] Aggregate dividends declared during the period for each split-adjusted share of common stock outstanding. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `ebit` | DOUBLE | currency |  | [Income Statement] Earnings Before Interest and Tax is calculated by adding [TaxExp] and [IntExp] back to [NetInc]. |
| `ebitda` | DOUBLE | currency |  | [Metrics] EBITDA is a non-GAAP accounting metric that is widely used when assessing the performance of companies; calculated by adding [DepAmor] back to [EBIT]. |
| `ebitdamargin` | DOUBLE | ratio |  | [Metrics] Measures the ratio between a company's [EBITDA] and [Revenue]. |
| `ebitdausd` | DOUBLE | USD |  | [Metrics] [EBITDA] in USD; converted by [FXUSD]. |
| `ebitusd` | DOUBLE | USD |  | [Income Statement] [EBIT] in USD; converted by [FXUSD]. |
| `ebt` | DOUBLE | currency |  | [Metrics] Earnings Before Tax is calculated by adding [TaxExp] back to [NetInc]. |
| `eps` | DOUBLE | currency/share |  | [Income Statement] Earnings per share as calculated and reported by the company. Approximates to the amount of [NetIncCmn] for the period per each [SharesWA] after adjusting for [ShareFactor]. |
| `epsdil` | DOUBLE | currency/share |  | [Income Statement] Earnings per diluted share as calculated and reported by the company. Approximates to the amount of [NetIncCmn] for the period per each [SharesWADil] after adjusting for [ShareFactor].. |
| `epsusd` | DOUBLE | USD/share |  | [Income Statement] [EPS] in USD; converted by [FXUSD]. |
| `equity` | DOUBLE | currency |  | [Balance Sheet] A principal component of the balance sheet; in addition to [Liabilities] and [Assets]; that represents the total of all stockholders' equity (deficit) items; net of receivables from officers; directors; owners; and affiliates of the entity which are attributable to the parent. |
| `equityavg` | DOUBLE | currency |  | [Metrics] Average equity value for the period used in calculation of [ROE]; derived from [Equity]. |
| `equityusd` | DOUBLE | USD |  | [Balance Sheet] [Equity] in USD; converted by [FXUSD]. |
| `ev` | DOUBLE | USD |  | [Metrics] Enterprise value is a measure of the value of a business as a whole; calculated as [MarketCap] plus [DebtUSD] minus [CashnEqUSD]. |
| `evebit` | DOUBLE | ratio |  | [Metrics] Measures the ratio between [EV] and [EBITUSD]. |
| `evebitda` | DOUBLE | ratio |  | [Metrics] Measures the ratio between [EV] and [EBITDAUSD]. |
| `fcf` | DOUBLE | currency |  | [Metrics] Free Cash Flow is a measure of financial performance calculated as [NCFO] minus [CapEx]. |
| `fcfps` | DOUBLE | currency/share |  | [Metrics] Free Cash Flow per Share is a valuation metric calculated by dividing [FCF] by [SharesWA] and [ShareFactor]. |
| `fxusd` | DOUBLE | ratio |  | [Metrics] The exchange rate used for the conversion of foreign currency to USD for non-US companies that do not report in USD. |
| `gp` | DOUBLE | currency |  | [Income Statement] Aggregate revenue [Revenue] less cost of revenue [CoR] directly attributable to the revenue generation activity. |
| `grossmargin` | DOUBLE | ratio |  | [Metrics] Gross Margin measures the ratio between a company's [GP] and [Revenue]. |
| `intangibles` | DOUBLE | currency |  | [Balance Sheet] A component of [Assets] representing the carrying amounts of all intangible assets and goodwill as of the balance sheet date; net of accumulated amortization and impairment charges. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `intexp` | DOUBLE | currency |  | [Income Statement] Amount of the cost of borrowed funds accounted for as interest expense. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `invcap` | DOUBLE | currency |  | [Metrics] Invested capital is an input into the calculation of [ROIC]; and is calculated as: [Debt] plus [Assets] minus [Intangibles] minus [CashnEq] minus [LiabilitiesC]. Please note this calculation method is subject to change. |
| `invcapavg` | DOUBLE | currency |  | [Metrics] Average invested capital value for the period used in the calculation of [ROIC]; and derived from [InvCap]. Invested capital is an input into the calculation of [ROIC]; and is calculated as: [Debt] plus [Assets] minus [Intangibles] minus [CashnEq] minus [LiabilitiesC]. Please note this calculation method is subject to change. |
| `inventory` | DOUBLE | currency |  | [Balance Sheet] A component of [Assets] representing the amount after valuation and reserves of inventory expected to be sold; or consumed within one year or operating cycle; if longer. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `investments` | DOUBLE | currency |  | [Balance Sheet] A component of [Assets] representing the total amount of marketable and non-marketable securties; loans receivable; equity-method investments; and other invested assets. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `investmentsc` | DOUBLE | currency |  | [Balance Sheet] The current portion of [Investments]; reported if the company operates a classified balance sheet that segments current and non-current assets. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `investmentsnc` | DOUBLE | currency |  | [Balance Sheet] The non-current portion of [Investments]; reported if the company operates a classified balance sheet that segments current and non-current assets. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `liabilities` | DOUBLE | currency |  | [Balance Sheet] Sum of the carrying amounts as of the balance sheet date of all liabilities that are recognized. Principal components are [Debt]; [DeferredRev]; [Payables];[Deposits]; and [TaxLiabilities]. |
| `liabilitiesc` | DOUBLE | currency |  | [Balance Sheet] The current portion of [Liabilities]; reported if the company operates a classified balance sheet that segments current and non-current liabilities. |
| `liabilitiesnc` | DOUBLE | currency |  | [Balance Sheet] The non-current portion of [Liabilities]; reported if the company operates a classified balance sheet that segments current and non-current liabilities. |
| `marketcap` | DOUBLE | USD |  | [Metrics] Represents the product of [SharesBas]; [Price] and [ShareFactor]. |
| `ncf` | DOUBLE | currency |  | [Cash Flow Statement] Principal component of the cash flow statement representing the amount of increase (decrease) in cash and cash equivalents. Includes [NCFO]; investing [NCFI] and financing [NCFF] for continuing and discontinued operations; and the effect of exchange rate changes on cash [NCFX]. |
| `ncfbus` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCFI] representing the net cash inflow (outflow) associated with the acquisition & disposal of businesses; joint-ventures; affiliates; and other named investments. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `ncfcommon` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCFF] representing the net cash inflow (outflow) from common equity changes. Includes additional capital contributions from share issuances and exercise of stock options; and outflow from share repurchases.  Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `ncfdebt` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCFF] representing the net cash inflow (outflow) from issuance (repayment) of debt securities. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `ncfdiv` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCFF] representing dividends and dividend equivalents paid on common stock and restricted stock units. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `ncff` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCF] representing the amount of cash inflow (outflow) from financing activities; from continuing and discontinued operations. Principal components of financing cash flow are: issuance (purchase) of equity shares; issuance (repayment) of debt securities; and payment of dividends & other cash distributions. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `ncfi` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCF] representing the amount of cash inflow (outflow) from investing activities; from continuing and discontinued operations. Principal components of investing cash flow are: capital (expenditure) disposal of equipment [CapEx]; business (acquisitions) disposition [NCFBus] and investment (acquisition) disposal [NCFInv]. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `ncfinv` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCFI] representing the net cash inflow (outflow) associated with the acquisition & disposal of investments; including marketable securities and loan originations. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `ncfo` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCF] representing the amount of cash inflow (outflow) from operating activities; from continuing and discontinued operations. |
| `ncfx` | DOUBLE | currency |  | [Cash Flow Statement] A component of Net Cash Flow [NCF] representing the amount of increase (decrease) from the effect of exchange rate changes on cash and cash equivalent balances held in foreign currencies. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `netinc` | DOUBLE | currency |  | [Income Statement] The portion of profit or loss for the period; net of income taxes; which is attributable to the parent after the deduction of [NetIncNCI] from [ConsolInc]; and before the deduction of [PrefDivIS]. |
| `netinccmn` | DOUBLE | currency |  | [Income Statement] The amount of net income (loss) for the period due to common shareholders. Typically differs from [NetInc] to the parent entity due to the deduction of [PrefDivIS]. |
| `netinccmnusd` | DOUBLE | USD |  | [Income Statement] [NetIncCmn] in USD; converted by [FXUSD]. |
| `netincdis` | DOUBLE | currency |  | [Income Statement] Amount of loss (income) from a disposal group; net of income tax; reported as a separate component of income. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `netincnci` | DOUBLE | currency |  | [Income Statement] The portion of income which is attributable to non-controlling interest shareholders; subtracted from [ConsolInc] in order to obtain [NetInc]. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `netmargin` | DOUBLE | ratio |  | [Metrics] Measures the ratio between a company's [NetIncCmn] and [Revenue]. |
| `opex` | DOUBLE | currency |  | [Income Statement] Operating expenses represent the total expenditure on [SGnA]; [RnD] and other operating expense items; it excludes [CoR]. |
| `opinc` | DOUBLE | currency |  | [Income Statement] Operating income is a measure of financial performance before the deduction of [IntExp]; [TaxExp] and other Non-Operating items. It is calculated as [GP] minus [OpEx]. |
| `payables` | DOUBLE | currency |  | [Balance Sheet] A component of [Liabilities] representing trade and non-trade payables. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `payoutratio` | DOUBLE | ratio |  | [Metrics] The percentage of earnings paid as dividends to common stockholders. Calculated by dividing [DPS] by [EPSUSD]. |
| `pb` | DOUBLE | ratio |  | [Metrics] Measures the ratio between [MarketCap] and [EquityUSD]. |
| `pe` | DOUBLE | ratio |  | [Metrics] Measures the ratio between [MarketCap] and [NetIncCmnUSD] |
| `pe1` | DOUBLE | ratio |  | [Metrics] An alternative to [PE] representing the ratio between [Price] and [EPSUSD]. |
| `ppnenet` | DOUBLE | currency |  | [Balance Sheet] A component of [Assets] representing the amount after accumulated depreciation; depletion and amortization of physical assets used in the normal conduct of business to produce goods and services and not intended for resale. Includes Operating Right of Use Assets. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `prefdivis` | DOUBLE | currency |  | [Income Statement] Income statement item reflecting dividend payments to preferred stockholders. Subtracted from Net Income to Parent [NetInc] to obtain Net Income to Common Stockholders [NetIncCmn]. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `price` | DOUBLE | USD/share |  | [Entity] The price per common share adjusted for stock splits but not adjusted for dividends; used in the computation of [PE1]; [PS1]; [DivYield] and [SPS]. |
| `ps` | DOUBLE | ratio |  | [Metrics] Measures the ratio between [MarketCap] and [RevenueUSD]. |
| `ps1` | DOUBLE | ratio |  | [Metrics] An alternative calculation method to [PS]; that measures the ratio between a company's [Price] and it's [SPS]. |
| `receivables` | DOUBLE | currency |  | [Balance Sheet] A component of [Assets] representing trade and non-trade receivables. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `retearn` | DOUBLE | currency |  | [Balance Sheet] A component of [Equity] representing the cumulative amount of the entities undistributed earnings or deficit. May only be reported annually by certain companies; rather than quarterly. |
| `revenue` | DOUBLE | currency |  | [Income Statement] The amount of Revenue recognised from goods sold; services rendered; insurance premiums; or other activities that constitute an earning process. Interest income for financial institutions is reported net of interest expense and provision for credit losses. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `revenueusd` | DOUBLE | USD |  | [Income Statement] [Revenue] in USD; converted by [FXUSD]. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `rnd` | DOUBLE | currency |  | [Income Statement] A component of [OpEx] representing the aggregate costs incurred in a planned search or critical investigation aimed at discovery of new knowledge with the hope that such knowledge will be useful in developing a new product or service. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `roa` | DOUBLE | ratio |  | [Metrics] Return on assets measures how profitable a company is [NetIncCmn] relative to its total assets [AssetsAvg]. |
| `roe` | DOUBLE | ratio |  | [Metrics] Return on equity measures a corporation's profitability by calculating the amount of [NetIncCmn] returned as a percentage of [EquityAvg]. |
| `roic` | DOUBLE | ratio |  | [Metrics] Return on Invested Capital is a ratio estimated by dividing [EBIT] by [InvCapAvg]. [InvCap] is calculated as: [Debt] plus [Assets] minus [Intangibles] minus [CashnEq] minus [LiabilitiesC]. Please note this calculation method is subject to change. |
| `ros` | DOUBLE | ratio |  | [Metrics] Return on Sales is a ratio to evaluate a company's operational efficiency; calculated by dividing [EBIT] by [Revenue]. ROS is often a component of DuPont ROE analysis. |
| `sbcomp` | DOUBLE | currency |  | [Cash Flow Statement] A component of [NCFO] representing the total amount of noncash; equity-based employee remuneration. This may include the value of stock or unit options; amortization of restricted stock or units; and adjustment for officers' compensation. As noncash; this element is an add back when calculating net cash generated by operating activities using the indirect method. |
| `sgna` | DOUBLE | currency |  | [Income Statement] A component of [OpEx] representing the aggregate total costs related to selling a firm's product and services; as well as all other general and administrative expenses. Direct selling expenses (for example; credit; warranty; and advertising) are expenses that can be directly linked to the sale of specific products. Indirect selling expenses are expenses that cannot be directly linked to the sale of specific products; for example telephone expenses; Internet; and postal charges. General and administrative expenses include salaries of non-sales personnel; rent; utilities; communication; etc. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `sharefactor` | DOUBLE | ratio |  | [Entity] Share factor is a multiplicand in the calculation of [MarketCap] and is used to adjust for: American Depository Receipts (ADRs) that represent more or less than 1 underlying share; and; companies which have different earnings share for different share classes (eg Berkshire Hathaway - BRK.B). |
| `sharesbas` | DOUBLE | units |  | [Entity] The number of shares or other units outstanding of the entity's capital or common stock or other ownership interests; as stated on the cover of related periodic report (10-K/10-Q); after adjustment for stock splits. |
| `shareswa` | DOUBLE | units |  | [Income Statement] The weighted average number of shares or units issued and outstanding that are used by the company to calculate [EPS]; determined based on the timing of issuance of shares or units in the period. |
| `shareswadil` | DOUBLE | units |  | [Income Statement] The weighted average number of shares or units issued and outstanding that are used by the company to calculate [EPSDil]; determined based on the timing of issuance of shares or units in the period. |
| `sps` | DOUBLE | USD/share |  | [Metrics] Sales per Share measures the ratio between [RevenueUSD] and [SharesWA] as adjusted by [ShareFactor]. |
| `tangibles` | DOUBLE | currency |  | [Metrics] The value of tangibles assets calculated as the difference between [Assets] and [Intangibles]. |
| `taxassets` | DOUBLE | currency |  | [Balance Sheet] A component of [Assets] representing tax assets and receivables. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `taxexp` | DOUBLE | currency |  | [Income Statement] Amount of current income tax expense (benefit) and deferred income tax expense (benefit) pertaining to continuing operations. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `taxliabilities` | DOUBLE | currency |  | [Balance Sheet] A component of [Liabilities] representing outstanding tax liabilities. Where this item is not contained on the company consolidated financial statements and cannot otherwise be imputed the value of 0 is used. |
| `tbvps` | DOUBLE | currency/share |  | [Metrics] Measures the ratio between [Tangibles] and [SharesWA] as adjusted by [ShareFactor]. |
| `workingcapital` | DOUBLE | currency |  | [Metrics] Working capital measures the difference between [AssetsC] and [LiabilitiesC]. |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |
| `_partition_year` | BIGINT |  |  | Storage partition year; not a source financial field. |

### daily

Daily fundamental and valuation metrics. Stored rows in this normalization: 40,021,891.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `ticker` | VARCHAR | text | Yes | The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. The ACTIONS table provides a record of historical ticker changes. |
| `date` | DATE | date (YYYY-MM-DD) | Yes | The trade date of the price observations used in determining [MarketCap]; [PE]; [PS] etc. |
| `lastupdated` | DATE | date (YYYY-MM-DD) |  | The last date at which this line item was updated; typically used to filter date to be retrieved for syncing to local records. |
| `ev` | DOUBLE | USD millions |  | Enterprise value is a measure of the value of a business as a whole; calculated as [MarketCap] plus [DebtUSD] minus [CashnEqUSD]. [MarketCap] is calculated by us; and the remaining figures are sourced from the most recent SEC form 10 filings. |
| `evebit` | DOUBLE | ratio |  | Measures the ratio between [EV] and [EBITUSD]. EBITUSD is derived from the most recent SEC form 10 filings. |
| `evebitda` | DOUBLE | ratio |  | Measures the ratio between [EV] and [EBITDAUSD]. EBITDAUSD is derived from the most recent SEC form 10 filings. |
| `marketcap` | DOUBLE | USD millions |  | Represents the product of [SharesBas]; [Price] and [ShareFactor]. [SharesBas] is sourced from the most recent SEC form 10 filing. |
| `pb` | DOUBLE | ratio |  | Measures the ratio between [MarketCap] and [EquityUSD]. [EquityUSD] is sourced from the most recent SEC form 10 filing. |
| `pe` | DOUBLE | ratio |  | Measures the ratio between [MarketCap] and [NetIncCmnUSD]. [NetIncCmnUSD] is sourced from the most recent SEC form 10 filings. |
| `ps` | DOUBLE | ratio |  | Measures the ratio between [MarketCap] and [RevenueUSD]. [RevenueUSD] is sourced from the most recent SEC form 10 filings. |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |
| `_partition_year` | BIGINT |  |  | Storage partition year; not a source financial field. |

### events

Material company event codes. Stored rows in this normalization: 2,548,011.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `ticker` | VARCHAR | text | Yes | The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. The ACTIONS table provides a record of historical ticker changes. |
| `date` | DATE | date (YYYY-MM-DD) | Yes | The date of the form 8 SEC filing. |
| `eventcodes` | VARCHAR | text |  | Each type of event is assigned a 2-digit numeric code which are described in this INDICATORS table where the table field equals EVENTCODES. |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |
| `_partition_year` | BIGINT |  |  | Storage partition year; not a source financial field. |

### sp500

Historical/current index membership source rows. Stored rows in this normalization: 60,191.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `date` | DATE | date (YYYY-MM-DD) | Yes | The action date (YYYY-MM-DD). For action=added and action=removed this is the effective index-membership date (not the announcement date). For action=historical this is the quarter-end snapshot date. For action=current this is our data refresh date. We do not distinguish between market open and close at present. |
| `action` | VARCHAR | text | Yes | The type of S&P500 membership record. current: full set of present constituents; date is our data refresh date; contraticker is N/A. added: security entered the index; date is the effective membership date (not the announcement date); contraticker is the security removed in a paired swap when applicable. removed: security left the index; date is the effective membership date (not the announcement date); contraticker is the security added in a paired swap when applicable. historical: complete constituent snapshot on a calendar quarter-end (31 March; 30 June; 30 September; 31 December) from 1998-03-31 forward; one row per member on that date; contraticker is N/A. |
| `ticker` | VARCHAR | text | Yes | The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. In the SP500 table; ticker and name always use the current Sharadar identifiers (history is rewired after ticker changes). Historical market symbols are recorded in the ACTIONS table (tickerchangefrom / tickerchangeto). Join to TICKERS on ticker (typically where table=SEP) to obtain permaticker and other metadata. |
| `name` | VARCHAR | text |  | The name of the issuer associated with ticker. As with ticker; names in the SP500 table reflect current labeling rather than the name as of the historical date. |
| `contraticker` | VARCHAR | text |  | The contra ticker is the opposing ticker entry when a membership swap is recorded. Where action=added it is the ticker removed in the same change; where action=removed it is the ticker added. N/A when there is no paired replacement (for example certain alternative share-class changes; see note). |
| `contraname` | VARCHAR | text |  | The name of the contra issuer corresponding to contraticker; or N/A when not applicable. |
| `note` | VARCHAR | text |  | Notes and additional information regarding additions to and removals from the S&P500. When known; the stated reason for the change (market capitalization; acquisition; spin-off; and similar). Also used for alternative share-class notes (alternative share class added; alternative share class removed without replacement). |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |
| `_partition_year` | BIGINT |  |  | Storage partition year; not a source financial field. |

### funds

Separate fund prices and benchmark inputs. Stored rows in this normalization: 15,896,402.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `ticker` | VARCHAR | text | Yes | The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. The ACTIONS table provides a record of historical ticker changes. |
| `date` | DATE | date (YYYY-MM-DD) | Yes | The trade date of the price observations. |
| `open` | DOUBLE | USD/share |  | The official exchange opening price; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. |
| `high` | DOUBLE | USD/share |  | The high share price; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. |
| `low` | DOUBLE | USD/share |  | The low share price; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. |
| `close` | DOUBLE | USD/share |  | The official exchange close price; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. |
| `volume` | DOUBLE | numeric |  | The daily traded volume across all exchanges; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. Includes opening and closing cross volume if applicable. |
| `closeadj` | DOUBLE | USD/share |  | The official exchange close price; adjusted for stock splits; stock dividends; cash dividends and spinoffs. |
| `closeunadj` | DOUBLE | USD/share |  | The official exchange close price; not adjusted for stock splits; stock dividends; cash dividends or spinoffs. |
| `lastupdated` | DATE | date (YYYY-MM-DD) |  | The last date at which this line item was updated; typically used to filter data to be retrieved for syncing to local records. |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |
| `_partition_year` | BIGINT |  |  | Storage partition year; not a source financial field. |

### metrics

Provider price and technical metrics. Stored rows in this normalization: 31,121.

| Column | DuckDB type | Source unit | Key | Provider definition / normalization note |
| --- | --- | --- | --- | --- |
| `ticker` | VARCHAR | text | Yes | The ticker is a unique identifier for a security in the database. Where a company is delisted and the ticker subsequently recycled for use by a different company; we utilise that ticker for the currently active company and append a number to the ticker of the delisted company. The ACTIONS table provides a record of historical ticker changes. |
| `date` | DATE | date (YYYY-MM-DD) | Yes | The trade date of the most recent price and volume available. |
| `lastupdated` | DATE | date (YYYY-MM-DD) |  | Last updated date represents the last date that this table entry was updated; which is useful to users when updating their local records. |
| `beta1y` | DOUBLE | ratio |  | The beta of the stock over 1 year relative to the market calculated using daily adjusted closing price of the stock (as adjusted for stock splits; dividends and spinoffs) relative to total returns of the market as represented by the adjusted closing prices of the SPY S&P500 ETF. Recalculated and updated on a weekly basis. |
| `beta5y` | DOUBLE | ratio |  | The beta of the stock over 5 years relative to the market calculated using monthly adjusted closing price of the stock (as adjusted for stock splits; dividends and spinoffs) relative to total returns of the market as represented by the adjusted closing prices of the SPY S&P500 ETF. Recalculated and updated on a weekly basis. |
| `dividendyieldforward` | DOUBLE | percent |  | The forward dividend yield; calculated by annualising the last regular cash dividend payment; dividing by the stock price and multiplying by 100. |
| `dividendyieldtrailing` | DOUBLE | percent |  | The trailing dividend yield; calculated by summing regular and special cash dividend payments in the last year; dividing by the stock price and multiplying by 100. |
| `high52w` | DOUBLE | USD/share |  | The highest price over the last 52 weeks as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. |
| `high5y` | DOUBLE | USD/share |  | The highest price over the last 5 years as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. |
| `low52w` | DOUBLE | USD/share |  | The lowest price over the last 52 weeks as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. |
| `low5y` | DOUBLE | USD/share |  | The lowest price over the last 5 years weeks as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. |
| `ma200d` | DOUBLE | USD/share |  | The 200 day moving average closing price as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. Not available if the stock has been trading less than 200 days. |
| `ma200w` | DOUBLE | USD/share |  | The 200 week moving average closing price as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. Not available if the stock has been trading less than 200 weeks. |
| `ma50d` | DOUBLE | USD/share |  | The 50 day moving average closing price as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. Not available if the stock has been trading less than 50 days. |
| `ma50w` | DOUBLE | USD/share |  | The 50 week moving average closing price as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. Not available if the stock has been trading less than 50 weeks. |
| `price` | DOUBLE | USD/share |  | The closing stock price on the date. |
| `return1y` | DOUBLE | percent |  | The total return over 1 year calculated using the closing price as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. Not available if the stock has been trading for less than 1 year. |
| `return5y` | DOUBLE | percent |  | The total return over 5 years calculated using the closing price as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. Not available if the stock has been trading for less than 5 years. |
| `returnytd` | DOUBLE | percent |  | The total return for the year to date calculated using the closing price as adjusted for stock splits and stock dividends; but not cash dividends or spinoffs. |
| `volume` | DOUBLE | numeric |  | The daily traded volume across all exchanges; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. Includes opening and closing cross volumes if applicable. |
| `volumeavg1m` | DOUBLE | numeric |  | The daily average traded volume over 1 month across all exchanges; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. Includes opening and closing cross volumes if applicable. |
| `volumeavg3m` | DOUBLE | numeric |  | The daily average traded volume over 3 months across all exchanges; adjusted for stock splits and stock dividends. Not adjusted for cash dividends or spinoffs. Includes opening and closing cross volumes if applicable. |
| `_source_provider` | VARCHAR |  |  | Provider recorded at normalization. |
| `_source_snapshot` | VARCHAR |  |  | Source download snapshot ID. |
| `_normalized_at` | TIMESTAMP |  |  | UTC normalization timestamp, stored without a timezone. |
| `_partition_year` | BIGINT |  |  | Storage partition year; not a source financial field. |


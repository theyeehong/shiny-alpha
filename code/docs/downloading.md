# Downloading full-history Sharadar data

## Native Ubuntu setup

Place this entire `shiny-alpha` directory in your native Ubuntu home, for example `~/shiny-alpha`. Run these commands inside Ubuntu. The application does not hardcode Windows drive letters or mounted-Windows paths.

```bash
cd ~/shiny-alpha/code
python3 --version  # Python 3.11 or newer
python3 -m venv .venv
source .venv/bin/activate
touch .env
chmod 600 .env
nano .env
```

Enter your **direct Sharadar** key as `SHARADAR_API_KEY=...` in `.env`. Get it at [Sharadar account](https://sharadar.com/account). Do not put the key in notebooks, source files, command-line arguments or chat. `.env` is ignored by Git. The simple loader supports literal `KEY=value` entries, optional quotes, and whole-line comments; it does not perform shell or variable expansion. Existing environment variables take precedence.

The ingestion milestone uses only Python's standard library. Run it directly without installing dependencies:

```bash
PYTHONPATH=src python -m shiny_alpha.main plan
PYTHONPATH=src python -m shiny_alpha.main sample
PYTHONPATH=src python -m shiny_alpha.main status
PYTHONPATH=src python -m shiny_alpha.main download
```

`plan` is offline. `sample` intentionally uses the documented public sample key and saves only five AAPL observations per table, outside full snapshots. It is a connectivity/schema smoke check, not subscription verification. `status` reads provider bulk-file metadata and also does not certify full-history entitlement. `download` requests `years=full` with your paid key; the public sample key is explicitly refused.

Alternatively, install the package with `python -m pip install -e .` and use `shiny-alpha plan`, `shiny-alpha download`, etc. The initial direct execution route requires no package downloads.

## Default scope

`configs/data/sharadar.toml` requests complete tables without active-only, ticker, date, field or dimension filters:

| Table | Purpose |
| --- | --- |
| descriptions | Provider field definitions |
| tickers | Security identities, metadata and delisted flags |
| actions | Corporate actions and listing/delisting events |
| stocks | Equity prices and adjustment fields |
| fundamentals | All financial statement dimensions, including as-reported observations |
| daily | Daily fundamental metrics |
| events | Material corporate events |
| sp500 | Historical index membership, for future research |
| funds | Separate fund prices, including benchmark inputs; not added to the stock universe |
| metrics | Provider price metrics; retain source semantics before using in research |

Investor tables can be requested explicitly, for example:

```bash
PYTHONPATH=src python -m shiny_alpha.main download --tables insiders holdings holdings_ticker holdings_investor
```

## Files and recovery

```text
data/raw/sharadar/snapshots/<RUN_ID>/
|-- manifest.json
|-- descriptions.csv.zip
|-- tickers.csv.zip
`-- ...
```

Downloads are sequential and streamed to `.part` files. Transient network errors trigger bounded retries; the interrupted table restarts from byte zero. Completed files are published only after checking ZIP CRC integrity, expected CSV columns, at least one data row and SHA-256. Archives remain compressed; no full-table in-memory load or extraction is required.

The manifest records requested scope, acquisition times, file sizes, hashes and CSV member metadata. It deliberately omits API keys and signed download URLs. It is a record of acquisition, not certification of historical completeness or point-in-time eligibility. Those checks belong in normalization and research validation. Different tables may be published at different source times; this is not a transactional cross-table snapshot.

Resume an interrupted run using its printed ID and the same configuration/table list:

```bash
PYTHONPATH=src python -m shiny_alpha.main download --resume RUN_ID
```

Completed archives are rehashed and skipped. Missing or changed completed archives cause an error for investigation. Separate fresh runs preserve previous snapshots. A single-writer lock prevents two processes from writing the same run. After a hard process termination, remove only that run's `.download.lock` after confirming no downloader is still using it.

Raw downloads and actual portfolio records are ignored by Git; arrange a separate backup for them.

## Verification

```bash
PYTHONPATH=src python -m unittest discover -s tests/unit -v
```

The tests exercise recovery, tampering, schema failures, truncated transfers, authentication failures, retries, redirect credential handling, paths and environment loading.

Sources: [Direct API reference](https://sharadar.com/llms.txt), [fundamentals bulk API](https://sharadar.com/docs/fundamentals), [security metadata](https://sharadar.com/docs/tickers).
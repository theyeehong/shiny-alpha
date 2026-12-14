"""Multi-year synthetic prices for feature-cutoff and full-run tests."""

from dataclasses import asdict
from datetime import date, timedelta
import json
import math

from shiny_alpha.backtest.config import BacktestConfig
from shiny_alpha.data.ingestion import write_json
from shiny_alpha.data.normalization import normalize_snapshot
from shiny_alpha.data.storage.catalog import build_catalog
from shiny_alpha.data.validation import audit_snapshot
from shiny_alpha.execution.fees.moomoo_malaysia import MoomooMalaysiaFees
from shiny_alpha.research.readiness import research_check
from tests.fixtures.snapshot import RUN_ID, create_snapshot, replace_table


def prepare_backtest(root, sp500_rows=None, sectors=None):
    paths, folder = create_snapshot(root, all_tables=True)
    source_path = folder / "manifest.json"
    source = json.loads(source_path.read_text())
    for table in ("insiders", "holdings", "holdings_ticker", "holdings_investor"):
        source["requested_tables"].remove(table)
        source["tables"].pop(table)
    write_json(source_path, source)
    sessions, current = [], date(2018, 1, 1)
    while current <= date(2020, 6, 30):
        if current.weekday() < 5:
            sessions.append(current)
        current += timedelta(days=1)
    header = ["ticker", "date", "open", "high", "low", "close", "volume", "closeadj", "closeunadj", "lastupdated"]
    stocks, funds = [], []
    for index, day in enumerate(sessions):
        for ticker, price in (("AAPL", 10 + index * 0.02 + math.sin(index / 7) * 0.04),
                              ("OLD", 15 + index * 0.01 + math.sin(index / 5) * 0.02)):
            stocks.append([ticker, day.isoformat(), price, price + 0.1, price - 0.1, price,
                           1000000, price, price, "2020-07-01"])
        price = 100 + index * 0.01
        funds.append(["SPY", day.isoformat(), price, price + 0.1, price - 0.1, price,
                      1000000, price, price, "2020-07-01"])
    replace_table(folder, "stocks", header, stocks)
    replace_table(folder, "funds", header, funds)
    columns = ["table", "permaticker", "ticker", "isdelisted", "firstpricedate", "lastpricedate", "category"]
    tickers = [
        ["stocks", "00123", "AAPL", "N", sessions[0], sessions[-1], "Domestic Common Stock Primary Class"],
        ["stocks", "00456", "OLD", "Y", sessions[0], sessions[-1], "Domestic Common Stock Primary Class"],
    ]
    if sectors is not None:
        columns.append("sector")
        for row, sector in zip(tickers, sectors, strict=True):
            row.append(sector)
    replace_table(folder, "tickers", columns, tickers)
    replace_table(folder, "actions", ["date", "action", "ticker", "name", "value", "contraticker", "contraname"],
                  [[sessions[0], "listed", "AAPL", "Synthetic", "", "", ""]])
    if sp500_rows is not None:
        replace_table(folder, "sp500", ["date", "action", "ticker"], sp500_rows)
    report = audit_snapshot(paths, RUN_ID, emit=lambda line: None)
    assert json.loads(report.read_text())["status"] == "passed"
    normalized = normalize_snapshot(paths, RUN_ID, "512MB", 1, emit=lambda line: None)
    catalog = build_catalog(paths, RUN_ID, emit=lambda line: None)
    checks = research_check(paths, RUN_ID, verify_hashes=True, memory_limit="512MB", threads=1, emit=lambda line: None)
    assert json.loads(checks.read_text())["status"] == "passed"
    profile = paths.code / "configs/brokers/synthetic_zero.toml"
    profile.parent.mkdir(parents=True)
    values = {key: 4.5 if key == "usd_myr" else 0 for key in asdict(MoomooMalaysiaFees())}
    profile.write_text("[fees]\n" + "\n".join(f"{key} = {value}" for key, value in values.items()) +
                       '\n[assumptions]\nprofile = "synthetic zero fees, not a broker quote"\n')
    config = BacktestConfig(start=date(2019, 3, 1), end=date(2019, 6, 30), holdings=2, max_weight=1,
                            memory_limit="512MB", threads=1, fee_config="configs/brokers/synthetic_zero.toml",
                            slippage_bps=0)
    return paths, normalized, catalog, checks, config

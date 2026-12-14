"""Tiny source snapshot covering delistings, split prices and filing cutoffs."""

import csv
import io
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from shiny_alpha.core.paths import ProjectPaths
from shiny_alpha.data.ingestion import checksum, write_json


RUN_ID = "synthetic_snapshot"


def payloads(all_tables=False):
    tables = {
        "tickers": (
            ["table", "permaticker", "ticker", "isdelisted", "firstpricedate", "lastpricedate"],
            [["stocks", "00123", "AAPL", "N", "2019-01-01", "2020-06-01"],
             ["stocks", "00456", "OLD", "Y", "2019-01-01", "2020-01-02"]],
        ),
        "stocks": (
            ["ticker", "date", "open", "high", "low", "close", "volume", "closeadj", "closeunadj", "lastupdated"],
            [["AAPL", "2020-01-02", "99", "101", "98", "100", "10000", "95", "400", "2020-06-01"],
             ["AAPL", "2020-01-03", "100", "103", "99", "102", "11000", "97", "408", "2020-06-01"],
             ["OLD", "2020-01-02", "10", "11", "9", "10", "1000", "10", "10", "2020-06-01"]],
        ),
        "fundamentals": (
            ["ticker", "dimension", "date", "calendardate", "reportperiod", "fiscalperiod", "revenue", "lastupdated"],
            [["AAPL", dimension, "2020-02-15", "2019-12-31", "2019-12-31", "FY", "100", "2020-06-01"]
             for dimension in ["ARQ", "ARY", "ART", "MRQ", "MRY", "MRT"]] +
            [["AAPL", "ARQ", "2020-05-15", "2020-03-31", "2020-03-31", "Q1", "200", "2020-06-01"]],
        ),
        "actions": (
            ["date", "action", "ticker", "name", "value", "contraticker", "contraname"],
            [["2020-01-02", "dividend", "AAPL", "Apple", "0.2", "", ""]],
        ),
    }
    primary = {
        "tickers": {"table", "permaticker", "ticker"}, "stocks": {"ticker", "date"},
        "fundamentals": {"ticker", "dimension", "date"},
        "actions": {"date", "action", "ticker", "name", "contraticker", "contraname"},
        "descriptions": {"table", "indicator"},
    }
    if all_tables:
        tables.update({
            "daily": (["ticker", "date", "marketcap"], [["AAPL", "2020-01-02", "1000"]]),
            "events": (["ticker", "date", "eventcodes"], [["AAPL", "2020-01-02", "2.02"]]),
            "sp500": (["date", "action", "ticker"], [["2020-01-02", "added", "AAPL"]]),
            "funds": (tables["stocks"][0], [["SPY", "2020-01-02", "300", "302", "299", "301", "10000", "290", "301", "2020-06-01"]]),
            "metrics": (["ticker", "date", "beta1y"], [["AAPL", "2020-01-02", "1.2"]]),
            "insiders": (["ticker", "filingdate", "transactiondate", "ownername", "transactionshares"],
                         [["AAPL", "2020-01-03", "2020-01-02", "Synthetic Owner", "100"]]),
            "holdings": (["ticker", "investorid", "securitytype", "date", "value", "units"],
                         [["AAPL", "00012", "SH", "2020-03-31", "100", "1"]]),
            "holdings_ticker": (["date", "ticker", "shrholders"], [["2020-03-31", "AAPL", "1"]]),
            "holdings_investor": (["date", "investorid", "investorname", "value"],
                                  [["2020-03-31", "00012", "Synthetic Investor", "100"]]),
        })
        primary.update({
            "daily": {"ticker", "date"}, "events": {"ticker", "date"},
            "sp500": {"date", "action", "ticker"}, "funds": {"ticker", "date"},
            "metrics": {"ticker", "date"},
            "insiders": {"ticker", "filingdate", "transactiondate", "ownername"},
            "holdings": {"ticker", "investorid", "securitytype", "date"},
            "holdings_ticker": {"date", "ticker"}, "holdings_investor": {"date", "investorid"},
        })
    numeric = {"open", "high", "low", "close", "volume", "closeadj", "closeunadj", "revenue", "value",
               "marketcap", "beta1y", "transactionshares", "units", "shrholders"}
    dates = {"date", "calendardate", "reportperiod", "lastupdated", "firstpricedate", "lastpricedate",
             "filingdate", "transactiondate"}
    definitions = []
    headers = {name: header for name, (header, _) in tables.items()}
    headers["descriptions"] = ["table", "indicator", "isPrimaryKey", "unitType"]
    for table, header in headers.items():
        for field in header:
            unit = "numeric" if field in numeric else "date" if field in dates else "text"
            if field.lower() in {"isdelisted", "isprimarykey"}:
                unit = "Y/N"
            definitions.append([table, field, "Y" if field.lower() in primary[table] else "N", unit])
    return {"descriptions": (headers["descriptions"], definitions), **tables}


def write_archive(folder: Path, table: str, header, rows):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows(rows)
    path = folder / f"{table}.csv.zip"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr(f"{table}.csv", buffer.getvalue())
    return {"status": "complete", "filename": path.name, "bytes": path.stat().st_size,
            "sha256": checksum(path)}


def create_snapshot(root: Path, all_tables=False):
    (root / "code").mkdir(parents=True)
    (root / "data").mkdir()
    paths = ProjectPaths.discover(root)
    folder = paths.raw / "sharadar/snapshots" / RUN_ID
    folder.mkdir(parents=True)
    data = payloads(all_tables)
    manifest = {"schema_version": 1, "provider": "sharadar_direct", "run_id": RUN_ID,
                "status": "complete", "history": "full", "requested_tables": list(data),
                "tables": {table: write_archive(folder, table, *content) for table, content in data.items()}}
    write_json(folder / "manifest.json", manifest)
    return paths, folder


def replace_table(folder: Path, table: str, header, rows):
    path = folder / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["tables"][table] = write_archive(folder, table, header, rows)
    write_json(path, manifest)

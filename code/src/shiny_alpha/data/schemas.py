"""Shared source schemas; identifiers and source units are never guessed away."""

from dataclasses import dataclass
from datetime import date
import math

from shiny_alpha.data.ingestion import validate_header


ALIASES = {
    "sf1": "fundamentals", "sep": "stocks", "sfp": "funds", "sf2": "insiders",
    "sf3": "holdings", "sf3a": "holdings_ticker", "sf3b": "holdings_investor",
    "indicators": "descriptions",
}
DATES = frozenset({
    "date", "datekey", "calendardate", "reportperiod", "lastupdated", "firstadded",
    "firstpricedate", "lastpricedate", "firstquarter", "lastquarter", "filingdate",
    "transactiondate", "dateexercisable", "expirationdate",
})
IDENTIFIERS = frozenset({
    "ticker", "permaticker", "investorid", "siccode", "cusips", "cusip", "cik",
    "ownerid", "table", "indicator", "dimension", "fiscalperiod", "currency",
    "contraticker", "relatedtickers", "eventcodes", "securitytype", "transactioncode",
})
FALLBACK_KEYS = {
    "descriptions": ("table", "indicator"),
    "tickers": ("table", "permaticker", "ticker"),
    "stocks": ("ticker", "date"), "funds": ("ticker", "date"),
    "fundamentals": ("ticker", "dimension", "date"),
    "daily": ("ticker", "date"), "metrics": ("ticker", "date"),
    "events": ("ticker", "date"), "sp500": ("date", "action", "ticker"),
    "actions": ("date", "action", "ticker", "name", "contraticker", "contraname"),
    "holdings": ("ticker", "investorid", "securitytype", "date"),
    "holdings_ticker": ("date", "ticker"), "holdings_investor": ("date", "investorid"),
}
NUMERICS = {
    "stocks": {"open", "high", "low", "close", "volume", "closeadj", "closeunadj"},
    "funds": {"open", "high", "low", "close", "volume", "closeadj", "closeunadj"},
    "daily": {"ev", "evebit", "evebitda", "marketcap", "pb", "pe", "ps"},
    "actions": {"value"},
}
BOOL_TRUE = frozenset({"y", "yes", "true", "1"})
BOOL_FALSE = frozenset({"n", "no", "false", "0"})


def canonical_table(name: str) -> str:
    name = name.strip().lower()
    return ALIASES.get(name, name)


def canonical_header(header: list[str]) -> tuple[str, ...]:
    result = tuple(name.strip().lower() for name in header)
    if not result or any(not name for name in result) or len(result) != len(set(result)):
        raise ValueError("Empty or duplicate CSV column names.")
    if any(name.startswith("_source_") or name in {"_normalized_at", "_partition_year"} for name in result):
        raise ValueError("Source CSV uses reserved provenance/partition column names.")
    return result


def type_from_unit(unit: str) -> str:
    unit = unit.strip().lower()
    if unit in {"text", "string", "url"} or "text" in unit:
        return "VARCHAR"
    if unit in {"y/n", "boolean", "bool"}:
        return "BOOLEAN"
    if "date" in unit or unit == "yyyy-mm-dd":
        return "DATE"
    if (unit in {"numeric", "number", "integer", "ratio", "percentage", "percent", "units"}
            or unit.startswith(("currency", "usd", "unit ", "units "))):
        return "DOUBLE"
    return "VARCHAR"


@dataclass(frozen=True)
class TableSchema:
    table: str
    columns: tuple[str, ...]
    types: dict[str, str]
    units: dict[str, str]
    primary_keys: tuple[str, ...]
    required_values: tuple[str, ...]
    untyped_columns: tuple[str, ...]

    @property
    def date_column(self) -> str | None:
        for name in ("date", "datekey", "transactiondate", "filingdate"):
            if name in self.columns:
                return name
        return None


def build_schema(table: str, header: list[str], dictionary: dict) -> TableSchema:
    columns = canonical_header(header)
    validate_header(list(columns), table)
    definitions = dictionary.get(table, {})
    types, units, unknown = {}, {}, []
    for name in columns:
        definition = definitions.get(name, {})
        unit = definition.get("unit", "")
        units[name] = unit
        if name in IDENTIFIERS:
            kind = "VARCHAR"
        elif name in DATES:
            kind = "DATE"
        elif name in {"isdelisted", "isfilter", "isprimarykey"}:
            kind = "BOOLEAN"
        elif name in NUMERICS.get(table, set()):
            kind = "DOUBLE"
        else:
            kind = type_from_unit(unit)
            if not definition:
                unknown.append(name)
        types[name] = kind
    keys = tuple(name for name, definition in definitions.items() if definition.get("primary_key"))
    keys = keys or FALLBACK_KEYS.get(table, ())
    # Legacy fundamental files call the direct API's `date` field `datekey`.
    if table == "fundamentals":
        keys = tuple("datekey" if key == "date" and "date" not in columns else
                     "date" if key == "datekey" and "datekey" not in columns else key for key in keys)
    if not keys:
        raise ValueError(f"No primary-key definition for {table}; provide its descriptions table.")
    if missing := set(keys) - set(columns):
        raise ValueError(f"Missing primary-key columns for {table}: {', '.join(sorted(missing))}")
    # Composite descriptive keys can legitimately contain null counterparties.
    required = tuple(name for name in keys if name in {
        "table", "indicator", "ticker", "permaticker", "investorid", "dimension",
        "date", "datekey", "action", "securitytype", "filingdate", "transactiondate",
    })
    return TableSchema(table, columns, types, units, keys, required, tuple(unknown))


def parse_value(value: str, kind: str):
    value = value.strip()
    if not value:
        return None
    if kind == "VARCHAR":
        return value
    if kind == "DATE":
        if len(value) != 10 or value[4] != "-" or value[7] != "-":
            raise ValueError("Expected YYYY-MM-DD")
        return date.fromisoformat(value)
    if kind == "BOOLEAN":
        if value.lower() in BOOL_TRUE:
            return True
        if value.lower() in BOOL_FALSE:
            return False
        raise ValueError("Unknown Boolean value")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Non-finite numeric value")
    return result
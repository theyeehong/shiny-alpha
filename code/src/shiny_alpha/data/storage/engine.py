"""Lazy optional dependency and shared safe SQL formatting."""

import re


def duckdb_module():
    try:
        import duckdb
    except ImportError:
        raise RuntimeError(
            "Parquet/catalog commands require DuckDB. In your venv run: "
            "python -m pip install -e '.[research]'"
        ) from None
    return duckdb


def identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def literal(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def processing_config(memory_limit: str, threads: int, temporary_directory) -> dict:
    if not isinstance(memory_limit, str) or not re.fullmatch(r"[1-9][0-9]*(?:\.[0-9]+)?(?:MB|GB)", memory_limit.upper()):
        raise ValueError("Memory limit must look like 8GB or 512MB.")
    if isinstance(threads, bool) or not isinstance(threads, int) or not 1 <= threads <= 64:
        raise ValueError("Threads must be between 1 and 64.")
    return {"memory_limit": memory_limit.upper(), "threads": str(threads),
            "temp_directory": str(temporary_directory)}

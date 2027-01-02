"""Run SQL with DuckDB's JSON profiler and read the resource metrics of FR-11."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from duckdb import DuckDBPyConnection

RESULT_TABLE = "_df_result"


def materialize(connection: DuckDBPyConnection, sql: str) -> None:
    """Execute a query completely without fetching rows into Python."""
    connection.execute(f"CREATE OR REPLACE TEMP TABLE {RESULT_TABLE} AS {sql}")


def profiled(connection: DuckDBPyConnection, sql: str, output: Path) -> tuple[int, int]:
    """Return (rows scanned, peak buffer memory in bytes) of one execution."""
    connection.execute("SET enable_profiling = 'json'")
    connection.execute(f"SET profiling_output = '{output.as_posix()}'")
    try:
        materialize(connection, sql)
    finally:
        connection.execute("PRAGMA disable_profiling")
    metrics = json.loads(output.read_text(encoding="utf-8"))
    return int(metrics["cumulative_rows_scanned"]), int(metrics["system_peak_buffer_memory"])

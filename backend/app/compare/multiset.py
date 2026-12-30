from typing import Literal

import duckdb
from pydantic import BaseModel, Field

FLOAT_TYPES = ("FLOAT", "DOUBLE")
SIGNIFICANT_FLOAT_DIGITS = 12


class EquivalenceRules(BaseModel):
    float_decimals: int = Field(default=9, ge=0, le=15)
    timestamp_precision: Literal["microseconds", "milliseconds", "seconds"] = "microseconds"
    check_column_types: bool = True
    sample_limit: int = Field(default=5, ge=0)


class ComparisonResult(BaseModel):
    equivalent: bool
    schema_match: bool
    schema_diff: list[str] = Field(default_factory=list)
    left_rows: int = 0
    right_rows: int = 0
    only_in_left: int = 0
    only_in_right: int = 0
    sample_only_in_left: list[list[str | None]] = Field(default_factory=list)
    sample_only_in_right: list[list[str | None]] = Field(default_factory=list)


def _bare(sql: str) -> str:
    return sql.strip().rstrip(";")


def describe_schema(con: duckdb.DuckDBPyConnection, sql: str) -> list[tuple[str, str]]:
    """Return [(column name, type)] of a query without running it."""
    return [(row[0], row[1]) for row in con.execute(f"DESCRIBE {_bare(sql)}").fetchall()]


def normalized_projection(schema: list[tuple[str, str]], rules: EquivalenceRules) -> str:
    """Project positional columns c0..cN with floats, timestamps and time zones normalized.

    Floats are rounded to float_decimals and then to 12 significant digits, so the
    summation order of a parallel plan never counts as a difference.
    """
    columns = []
    for index, (_, kind) in enumerate(schema):
        column = f"c{index}"
        if kind in FLOAT_TYPES:
            digits = SIGNIFICANT_FLOAT_DIGITS - 1
            rounded = f"round({column}::DOUBLE, {rules.float_decimals}) + 0.0"
            column = f"format('{{:.{digits}e}}', {rounded})"
        elif kind == "TIMESTAMP WITH TIME ZONE":
            column = (
                f"date_trunc('{rules.timestamp_precision}', make_timestamp(epoch_us({column})))"
            )
        elif kind.startswith("TIMESTAMP"):
            column = f"date_trunc('{rules.timestamp_precision}', {column})"
        columns.append(f"{column} AS c{index}")
    return ", ".join(columns)


def _schema_diff(
    left: list[tuple[str, str]], right: list[tuple[str, str]], rules: EquivalenceRules
) -> list[str]:
    if len(left) != len(right):
        return [f"column count {len(left)} != {len(right)}"]
    problems = []
    for index, ((left_name, left_type), (right_name, right_type)) in enumerate(
        zip(left, right, strict=True)
    ):
        if left_name != right_name:
            problems.append(f"column {index}: name {left_name} != {right_name}")
        elif rules.check_column_types and left_type != right_type:
            problems.append(f"column {left_name}: type {left_type} != {right_type}")
    return problems


def _samples(
    con: duckdb.DuckDBPyConnection, width: int, condition: str, limit: int
) -> list[list[str | None]]:
    columns = ", ".join(f"c{index}::VARCHAR" for index in range(width))
    rows = con.execute(
        f"SELECT {columns} FROM _df_diff WHERE {condition} ORDER BY ALL LIMIT {limit}"
    ).fetchall()
    return [list(row) for row in rows]


def compare_queries(
    con: duckdb.DuckDBPyConnection,
    left_sql: str,
    right_sql: str,
    rules: EquivalenceRules | None = None,
) -> ComparisonResult:
    """Require matching schemas, then compare rows as multisets counting every occurrence.

    NULL equals NULL. The conclusion only covers the data the queries ran on.
    """
    rules = rules or EquivalenceRules()
    left_schema, right_schema = describe_schema(con, left_sql), describe_schema(con, right_sql)
    diff = _schema_diff(left_schema, right_schema, rules)
    if diff:
        return ComparisonResult(equivalent=False, schema_match=False, schema_diff=diff)

    width = len(left_schema)
    names = ", ".join(f"c{index}" for index in range(width))
    sides = " UNION ALL ".join(
        f"SELECT {normalized_projection(schema, rules)}, {left} AS l, {1 - left} AS r "
        f"FROM ({_bare(sql)}) AS q({names})"
        for sql, schema, left in ((left_sql, left_schema, 1), (right_sql, right_schema, 0))
    )
    con.execute(
        f"CREATE OR REPLACE TEMP TABLE _df_counts AS "
        f"SELECT {names}, sum(l) AS l, sum(r) AS r FROM ({sides}) GROUP BY {names}"
    )
    con.execute("CREATE OR REPLACE TEMP TABLE _df_diff AS SELECT * FROM _df_counts WHERE l <> r")
    totals = con.execute(
        "SELECT coalesce(sum(l), 0)::BIGINT, coalesce(sum(r), 0)::BIGINT, "
        "coalesce(sum(greatest(l - r, 0)), 0)::BIGINT, "
        "coalesce(sum(greatest(r - l, 0)), 0)::BIGINT FROM _df_counts"
    ).fetchone()
    if totals is None:
        raise RuntimeError("The comparison returned no totals")
    result = ComparisonResult(
        equivalent=totals[2] == 0 and totals[3] == 0,
        schema_match=True,
        left_rows=totals[0],
        right_rows=totals[1],
        only_in_left=totals[2],
        only_in_right=totals[3],
        sample_only_in_left=_samples(con, width, "l > r", rules.sample_limit),
        sample_only_in_right=_samples(con, width, "r > l", rules.sample_limit),
    )
    con.execute("DROP TABLE _df_diff")
    con.execute("DROP TABLE _df_counts")
    return result

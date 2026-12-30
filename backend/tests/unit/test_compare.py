from collections.abc import Iterator

import duckdb
import pytest

from app.compare.benchmark import TimingSamples, is_faster, measure
from app.compare.multiset import EquivalenceRules, compare_queries


@pytest.fixture
def con() -> Iterator[duckdb.DuckDBPyConnection]:
    with duckdb.connect() as connection:
        yield connection


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (
            "SELECT * FROM (VALUES (1, 'a'), (2, 'b')) t(x, y)",
            "SELECT * FROM (VALUES (2, 'b'), (1, 'a')) t(x, y)",
        ),
        (
            "SELECT * FROM (VALUES (1), (NULL), (NULL)) t(x)",
            "SELECT * FROM (VALUES (NULL), (NULL), (1)) t(x)",
        ),
        ("SELECT 0.1::DOUBLE + 0.2::DOUBLE AS x", "SELECT 0.3::DOUBLE AS x"),
        ("SELECT 1234567890.123::DOUBLE AS x", "SELECT 1234567890.1230001::DOUBLE AS x"),
        ("SELECT -0.0::DOUBLE AS x", "SELECT 0.0::DOUBLE AS x"),
        (
            "SELECT TIMESTAMPTZ '2026-01-01 07:00:00+07' AS x",
            "SELECT TIMESTAMPTZ '2026-01-01 00:00:00+00' AS x",
        ),
        ("SELECT 1 AS x WHERE false", "SELECT 2 AS x WHERE false;"),
    ],
    ids=["order", "nulls", "float", "large-float", "negative-zero", "time-zone", "empty"],
)
def test_equivalent_results(con: duckdb.DuckDBPyConnection, left: str, right: str) -> None:
    assert compare_queries(con, left, right).equivalent


def test_duplicate_counts_matter_even_when_row_counts_match(
    con: duckdb.DuckDBPyConnection,
) -> None:
    result = compare_queries(
        con,
        "SELECT * FROM (VALUES ('a'), ('a'), ('b')) t(x)",
        "SELECT * FROM (VALUES ('a'), ('b'), ('b')) t(x)",
    )
    assert not result.equivalent
    assert (result.left_rows, result.right_rows) == (3, 3)
    assert (result.only_in_left, result.only_in_right) == (1, 1)
    assert (result.sample_only_in_left, result.sample_only_in_right) == ([["a"]], [["b"]])


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("SELECT 1 AS x", "SELECT 1 AS y"),
        ("SELECT 1 AS x", "SELECT 1::BIGINT AS x"),
        ("SELECT 1 AS x, 2 AS y", "SELECT 1 AS x"),
    ],
    ids=["name", "type", "count"],
)
def test_different_schemas_are_never_equivalent(
    con: duckdb.DuckDBPyConnection, left: str, right: str
) -> None:
    result = compare_queries(con, left, right)
    assert not result.equivalent
    assert not result.schema_match
    assert result.schema_diff


def test_timestamp_precision_is_a_rule(con: duckdb.DuckDBPyConnection) -> None:
    left, right = (
        "SELECT TIMESTAMP '2026-01-01 00:00:00.5' AS x",
        "SELECT TIMESTAMP '2026-01-01' AS x",
    )
    assert not compare_queries(con, left, right).equivalent
    assert compare_queries(
        con, left, right, EquivalenceRules(timestamp_precision="seconds")
    ).equivalent


def test_faster_requires_improvement_above_threshold_and_noise() -> None:
    steady = TimingSamples(seconds=[1.0, 1.0, 1.0, 1.0, 1.0])
    assert is_faster(steady, TimingSamples(seconds=[0.5] * 5), 0.1).faster
    assert not is_faster(steady, TimingSamples(seconds=[0.95] * 5), 0.1).faster
    noisy = TimingSamples(seconds=[0.4, 0.5, 0.8, 1.2, 1.6])
    verdict = is_faster(noisy, TimingSamples(seconds=[0.4, 0.5, 0.7, 1.1, 1.5]), 0.1)
    assert not verdict.faster
    assert verdict.required_improvement > 0.1


def test_measure_excludes_warmup() -> None:
    calls: list[int] = []
    assert len(measure(lambda: calls.append(1), repeats=3, warmup=2).seconds) == 3
    assert len(calls) == 5

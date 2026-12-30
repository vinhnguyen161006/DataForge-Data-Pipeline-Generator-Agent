import duckdb
import pytest

from app.codegen.refs import bind, to_model_sql, to_plain_sql
from app.compare.multiset import compare_queries
from app.optimizer.rules import normalize, rule_based_candidates

CATALOG = {
    "orders": {"id": "INTEGER", "customer": "INTEGER", "amount": "DOUBLE", "status": "VARCHAR"},
    "customers": {"id": "INTEGER", "region": "VARCHAR"},
}
QUERIES = {
    "filter_above_cte": """
        with joined as (
            select o.id, o.amount, o.status, c.region
            from __ref__.orders o left join __ref__.customers c on c.id = o.customer
        )
        select region, sum(amount) as total from joined where status = 'paid' group by region
    """,
    "correlated_subquery": """
        select c.id, c.region from __ref__.customers c
        where c.id in (select customer from __ref__.orders where amount > 50)
    """,
    "unused_columns": """
        select id from (select id, customer, amount * 2 as twice from __ref__.orders) s
    """,
}


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect()
    connection.execute(
        "CREATE TABLE orders AS SELECT i::INTEGER AS id, (i % 7)::INTEGER AS customer, "
        "(i % 101)::DOUBLE AS amount, if(i % 3 = 0, 'paid', 'open') AS status FROM range(500) t(i)"
    )
    connection.execute(
        "CREATE TABLE customers AS SELECT i::INTEGER AS id, if(i < 3, 'north', NULL) AS region "
        "FROM range(5) t(i)"
    )
    return connection


@pytest.mark.parametrize("name", QUERIES)
def test_rules_preserve_results(con: duckdb.DuckDBPyConnection, name: str) -> None:
    sql = QUERIES[name]
    relations = {table: table for table in CATALOG}
    candidates = rule_based_candidates(sql, CATALOG)
    assert candidates
    for rule, candidate in candidates:
        left = bind(sql, relations=relations, variables={})
        right = bind(candidate, relations=relations, variables={})
        assert compare_queries(con, left, right).equivalent, rule


def test_unparseable_sql_yields_no_candidates() -> None:
    assert rule_based_candidates("select from where") == []


def test_normalize_removes_formatting() -> None:
    assert normalize("select  a from t") == normalize("SELECT a\nFROM t")


def test_model_sql_round_trips_through_plain_sql() -> None:
    model = (
        "{{ config(materialized='table') }}\n"
        "select *, cast('{{ var('loaded_at') }}' as timestamp) t from {{ ref(\"silver_orders\") }}"
    )
    plain = to_plain_sql(model)
    assert plain == "select *, cast('__var__loaded_at' as timestamp) t from __ref__.silver_orders"
    assert to_plain_sql(to_model_sql(plain)) == plain
    assert "{{ ref('silver_orders') }}" in to_model_sql(normalize(plain))

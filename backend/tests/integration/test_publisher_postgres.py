"""Publication against a real PostgreSQL: fidelity, atomicity and idempotent retries."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import duckdb
import psycopg
import pytest

from app.publisher import postgres
from app.publisher.postgres import ReconciliationError, publish_version, serving_schema_name

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.integration

TYPED_MART = """
CREATE SCHEMA mart;
CREATE TABLE mart.fct AS SELECT * FROM (VALUES
  (1, 10.50::DECIMAL(12,2), 0.1::DOUBLE, DATE '2026-01-05', TIMESTAMP '2026-01-05 10:00:00.25',
   true, 'Hue', 1.5::FLOAT, 170141183460469231731687303715884105727::HUGEINT, [1, 2]),
  (1, 10.50, 0.1, DATE '2026-01-05', TIMESTAMP '2026-01-05 10:00:00.25',
   true, 'Hue', 1.5, 1, [1, 2]),
  (2, NULL, 'inf'::DOUBLE, NULL, NULL, false, 'H\u00e0 N\u1ed9i, "q"', 1e-30, 2, NULL),
  (3, 0.00, -1.23456789012345e300, DATE '1999-12-31', NULL, NULL, '', NULL, NULL, [])
) t(id, amount, ratio, day, moment, flag, city, small, big, items);
"""


@pytest.fixture
def dsn(database_url: str) -> str:
    return database_url.replace("+asyncpg", "")


@pytest.fixture
def slug(dsn: str) -> Iterator[str]:
    name = f"pub-{uuid4().hex[:10]}"
    yield name
    postgres.drop_old_staging(dsn, serving_schema_name(name), set())
    with psycopg.connect(dsn) as connection:
        connection.execute(f"DROP SCHEMA IF EXISTS {serving_schema_name(name)} CASCADE".encode())


def make_mart(path: Path, script: str) -> Path:
    with duckdb.connect(str(path)) as connection:
        connection.execute(script)
    return path


def served(dsn: str, slug: str, query: str) -> list[tuple[object, ...]]:
    with psycopg.connect(dsn) as connection:
        return connection.execute(
            query.format(schema=serving_schema_name(slug)).encode()
        ).fetchall()


def test_every_type_survives_and_a_new_version_replaces_the_old(
    dsn: str, slug: str, tmp_path: Path
) -> None:
    first = make_mart(tmp_path / "a.duckdb", TYPED_MART)
    result = publish_version(
        dsn, project_slug=slug, publication_id=uuid4(), duckdb_path=first, tables=["fct"]
    )
    assert result.published
    assert result.tables[0].loaded_rows == 4
    assert served(dsn, slug, "SELECT count(*), max(city) FROM {schema}.fct WHERE id = 1") == [
        (2, "Hue")
    ]

    second = make_mart(
        tmp_path / "b.duckdb", "CREATE SCHEMA mart; CREATE TABLE mart.dim AS SELECT 'x' AS code"
    )
    publish_version(
        dsn, project_slug=slug, publication_id=uuid4(), duckdb_path=second, tables=["dim"]
    )
    views = "SELECT table_name FROM information_schema.views WHERE table_schema = '{schema}'"
    assert served(dsn, slug, views) == [("dim",)]


def test_the_same_publication_twice_never_duplicates_rows(
    dsn: str, slug: str, tmp_path: Path
) -> None:
    mart = make_mart(tmp_path / "a.duckdb", TYPED_MART)
    publication = uuid4()
    for _ in range(2):
        publish_version(
            dsn, project_slug=slug, publication_id=publication, duckdb_path=mart, tables=["fct"]
        )
    assert served(dsn, slug, "SELECT count(*) FROM {schema}.fct") == [(4,)]


@pytest.mark.parametrize("broken_step", ["reconcile", "swap"])
def test_a_failed_publication_keeps_serving_the_previous_version(
    dsn: str, slug: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken_step: str
) -> None:
    mart = make_mart(tmp_path / "a.duckdb", TYPED_MART)
    publish_version(
        dsn, project_slug=slug, publication_id=uuid4(), duckdb_path=mart, tables=["fct"]
    )
    publication = uuid4()
    tables = ["fct"]
    if broken_step == "reconcile":
        load = postgres.load_staging

        def lossy(warehouse: str, path: Path, staging: str, names: list[str]) -> None:
            load(warehouse, path, staging, names)
            with psycopg.connect(warehouse) as connection:
                connection.execute(f"UPDATE {staging}.fct SET city = 'X' WHERE id = 3".encode())

        monkeypatch.setattr(postgres, "load_staging", lossy)
        with pytest.raises(ReconciliationError, match="fct"):
            publish_version(
                dsn, project_slug=slug, publication_id=publication, duckdb_path=mart, tables=tables
            )
    else:
        with pytest.raises(psycopg.errors.UndefinedTable):
            postgres.swap_serving_views(dsn, "missing_staging", serving_schema_name(slug), tables)
    assert served(dsn, slug, "SELECT count(*) FROM {schema}.fct WHERE city = 'X'") == [(0,)]
    assert served(dsn, slug, "SELECT count(*) FROM {schema}.fct") == [(4,)]

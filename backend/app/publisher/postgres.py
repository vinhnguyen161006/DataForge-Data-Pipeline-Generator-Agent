"""Load an approved mart into PostgreSQL, prove it arrived intact, then switch views to it.

This module imports nothing from the platform: the exported bundle ships it as
scripts/publish_to_postgres.py and runs the same code.
"""

import hashlib
import os
import re
import sys
import uuid
from pathlib import Path

import duckdb
import psycopg
from psycopg import sql
from pydantic import BaseModel

MART_SCHEMA = "mart"
FETCH_ROWS = 10_000
LOCK_TIMEOUT = "10s"
SLUG_CHARACTERS = 40

POSTGRES_TYPES = {
    "BOOLEAN": "boolean",
    "TINYINT": "smallint",
    "UTINYINT": "smallint",
    "SMALLINT": "smallint",
    "USMALLINT": "integer",
    "INTEGER": "integer",
    "UINTEGER": "bigint",
    "BIGINT": "bigint",
    "UBIGINT": "numeric",
    "HUGEINT": "numeric",
    "UHUGEINT": "numeric",
    "FLOAT": "real",
    "DOUBLE": "double precision",
    "DATE": "date",
    "TIME": "time",
    "TIMESTAMP": "timestamp",
    "TIMESTAMP_S": "timestamp",
    "TIMESTAMP_MS": "timestamp",
    "TIMESTAMP WITH TIME ZONE": "timestamptz",
    "UUID": "uuid",
}


class ReconciliationError(RuntimeError):
    """The staged tables differ from the approved mart, so nothing was published."""


class TableReconciliation(BaseModel):
    table: str
    source_rows: int
    loaded_rows: int
    source_checksum: str
    loaded_checksum: str
    matches: bool


class PublishResult(BaseModel):
    staging_schema: str
    serving_schema: str
    tables: list[TableReconciliation]
    published: bool


class _Column(BaseModel):
    name: str
    duckdb_type: str
    postgres_type: str


def serving_schema_name(project_slug: str) -> str:
    """Name the stable schema Metabase reads; long slugs keep a hash to stay unique."""
    name = re.sub(r"[^a-z0-9]+", "_", project_slug.lower())
    if len(name) > SLUG_CHARACTERS:
        name = name[: SLUG_CHARACTERS - 9] + "_" + hashlib.sha256(name.encode()).hexdigest()[:8]
    return f"mart_{name}"


def staging_schema_name(project_slug: str, publication_id: uuid.UUID) -> str:
    """Name the schema of one publication, so a new load never touches the served tables."""
    return f"{serving_schema_name(project_slug)}__{publication_id.hex[:12]}"


def open_mart(duckdb_path: Path) -> duckdb.DuckDBPyConnection:
    """Open the built database read-only, without access to other files or extensions."""
    return duckdb.connect(
        str(duckdb_path),
        read_only=True,
        config={
            "enable_external_access": "false",
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
        },
    )


def _columns(source: duckdb.DuckDBPyConnection, table: str) -> list[_Column]:
    rows = source.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
        [MART_SCHEMA, table],
    ).fetchall()
    if not rows:
        raise ValueError(f"The mart has no table {table}")
    return [
        _Column(
            name=name,
            duckdb_type=kind,
            postgres_type=(
                kind.replace("DECIMAL", "numeric")
                if kind.startswith("DECIMAL")
                else POSTGRES_TYPES.get(kind, "text")
            ),
        )
        for name, kind in rows
    ]


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _select_list(columns: list[_Column]) -> str:
    return ", ".join(
        _quote(column.name)
        if column.postgres_type != "text"
        else f"CAST({_quote(column.name)} AS VARCHAR)"
        for column in columns
    )


def _load_table(
    source: duckdb.DuckDBPyConnection,
    target: psycopg.Connection,
    staging: sql.Identifier,
    table: str,
) -> None:
    columns = _columns(source, table)
    name = sql.SQL("{}.{}").format(staging, sql.Identifier(table))
    definitions = sql.SQL(", ").join(
        sql.SQL("{} {}").format(sql.Identifier(column.name), sql.SQL(column.postgres_type))
        for column in columns
    )
    target.execute(sql.SQL("CREATE TABLE {} ({})").format(name, definitions))
    reader = source.execute(
        f"SELECT {_select_list(columns)} FROM {_quote(MART_SCHEMA)}.{_quote(table)}"
    )
    with (
        target.cursor() as cursor,
        cursor.copy(sql.SQL("COPY {} FROM STDIN (FORMAT BINARY)").format(name)) as copy,
    ):
        copy.set_types([column.postgres_type.split("(")[0] for column in columns])
        while rows := reader.fetchmany(FETCH_ROWS):
            for row in rows:
                copy.write_row(row)


def load_staging(
    warehouse_dsn: str, duckdb_path: Path, staging_schema: str, tables: list[str]
) -> None:
    """Recreate the staging schema and COPY every mart table into it, all or nothing.

    A retry drops what an earlier attempt left behind, so rows are never duplicated.
    """
    staging = sql.Identifier(staging_schema)
    with open_mart(duckdb_path) as source, psycopg.connect(warehouse_dsn) as target:
        target.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(staging))
        target.execute(sql.SQL("CREATE SCHEMA {}").format(staging))
        for table in tables:
            _load_table(source, target, staging, table)


def _duckdb_text(column: _Column) -> str:
    name = _quote(column.name)
    if column.postgres_type in {"real", "double precision"}:
        value = f"CAST({name} AS DOUBLE)"
        return (
            f"CASE WHEN isfinite({value}) THEN format('{{:.14e}}', {value}) "
            f"ELSE CAST({value} AS VARCHAR) END"
        )
    if column.postgres_type.startswith("timestamp"):
        return f"CAST(epoch_us({name}) AS VARCHAR)"
    return f"CAST({name} AS VARCHAR)"


def _postgres_text(column: _Column) -> str:
    name = _quote(column.name)
    if column.postgres_type in {"real", "double precision"}:
        value = f"{name}::float8"
        return (
            f"CASE {value} WHEN 'NaN' THEN 'nan' WHEN 'Infinity' THEN 'inf' "
            f"WHEN '-Infinity' THEN '-inf' "
            f"ELSE trim(to_char({value}, '9.99999999999999EEEE')) END"
        )
    if column.postgres_type.startswith("timestamp"):
        return f"((extract(epoch from {name}) * 1000000)::bigint)::text"
    return f"{name}::text"


def _row_hash(texts: list[str]) -> str:
    return "md5(" + " || ".join(f"coalesce(md5({text}), '-')" for text in texts) + ")"


def _source_checksum(
    source: duckdb.DuckDBPyConnection, table: str, columns: list[_Column]
) -> tuple[int, str]:
    row_hash = _row_hash([_duckdb_text(column) for column in columns])
    row = source.execute(
        f"SELECT count(*), coalesce(sum(CAST('0x' || substr({row_hash}, 1, 15) AS BIGINT)), 0)"
        f"::VARCHAR FROM {_quote(MART_SCHEMA)}.{_quote(table)}"
    ).fetchone()
    if row is None:
        raise RuntimeError("DuckDB returned no checksum")
    return int(row[0]), str(row[1])


def _loaded_checksum(
    target: psycopg.Connection, staging_schema: str, table: str, columns: list[_Column]
) -> tuple[int, str]:
    row_hash = _row_hash([_postgres_text(column) for column in columns])
    query = (
        f"SELECT count(*), coalesce(sum(('x' || substr({row_hash}, 1, 15))::bit(60)::bigint), 0)"
        f"::text FROM {_quote(staging_schema)}.{_quote(table)}"
    )
    row = target.execute(query.encode()).fetchone()
    if row is None:
        raise RuntimeError("PostgreSQL returned no checksum")
    return int(row[0]), str(row[1])


def reconcile(
    warehouse_dsn: str, duckdb_path: Path, staging_schema: str, tables: list[str]
) -> list[TableReconciliation]:
    """Compare row counts and order-independent checksums between DuckDB and staging.

    Each row is hashed from the text of its columns and the hashes are summed, so row
    order does not matter but every duplicate counts. Floats compare to 15 digits.
    """
    results = []
    with open_mart(duckdb_path) as source, psycopg.connect(warehouse_dsn) as target:
        target.execute("SET TIME ZONE 'UTC'")
        for table in tables:
            columns = _columns(source, table)
            source_rows, source_checksum = _source_checksum(source, table, columns)
            loaded_rows, loaded_checksum = _loaded_checksum(target, staging_schema, table, columns)
            results.append(
                TableReconciliation(
                    table=table,
                    source_rows=source_rows,
                    loaded_rows=loaded_rows,
                    source_checksum=source_checksum,
                    loaded_checksum=loaded_checksum,
                    matches=(source_rows, source_checksum) == (loaded_rows, loaded_checksum),
                )
            )
    return results


def served_staging_schema(warehouse_dsn: str, serving_schema: str) -> str | None:
    """Return the staging schema the serving views currently point to."""
    with psycopg.connect(warehouse_dsn) as target:
        row = target.execute(
            "SELECT obj_description(oid, 'pg_namespace') FROM pg_namespace WHERE nspname = %s",
            [serving_schema],
        ).fetchone()
    return row[0] if row else None


def swap_serving_views(
    warehouse_dsn: str, staging_schema: str, serving_schema: str, tables: list[str]
) -> None:
    """Point the serving views to the staging schema in one transaction (FR-14).

    If anything fails before the commit, dashboards keep serving the previous version.
    The schema comment records which staging schema is live.
    """
    serving = sql.Identifier(serving_schema)
    with psycopg.connect(warehouse_dsn) as target:
        target.execute(sql.SQL("SET LOCAL lock_timeout = {}").format(sql.Literal(LOCK_TIMEOUT)))
        target.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(serving))
        views = target.execute(
            "SELECT table_name FROM information_schema.views WHERE table_schema = %s",
            [serving_schema],
        ).fetchall()
        for (view,) in views:
            target.execute(sql.SQL("DROP VIEW {}.{}").format(serving, sql.Identifier(view)))
        for table in tables:
            target.execute(
                sql.SQL("CREATE VIEW {}.{} AS SELECT * FROM {}.{}").format(
                    serving,
                    sql.Identifier(table),
                    sql.Identifier(staging_schema),
                    sql.Identifier(table),
                )
            )
        target.execute(
            sql.SQL("COMMENT ON SCHEMA {} IS {}").format(serving, sql.Literal(staging_schema))
        )


def drop_old_staging(warehouse_dsn: str, serving_schema: str, keep: set[str]) -> None:
    """Remove staging schemas of this project that neither serve nor allow going back."""
    with psycopg.connect(warehouse_dsn) as target:
        rows = target.execute(
            "SELECT nspname FROM pg_namespace WHERE starts_with(nspname, %s)",
            [f"{serving_schema}__"],
        ).fetchall()
        for (name,) in rows:
            if name not in keep:
                target.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


def publish_version(
    warehouse_dsn: str,
    *,
    project_slug: str,
    publication_id: uuid.UUID,
    duckdb_path: Path,
    tables: list[str],
) -> PublishResult:
    """Load, reconcile and swap; stop before the swap on any mismatch.

    Running the same publication again after a crash finds either an unfinished staging
    schema, which is loaded again, or a finished swap, which is only verified.
    """
    serving = serving_schema_name(project_slug)
    staging = staging_schema_name(project_slug, publication_id)
    previous = served_staging_schema(warehouse_dsn, serving)
    if previous != staging:
        load_staging(warehouse_dsn, duckdb_path, staging, tables)
    results = reconcile(warehouse_dsn, duckdb_path, staging, tables)
    broken = [result.table for result in results if not result.matches]
    if broken:
        raise ReconciliationError(f"Staging differs from the approved mart: {', '.join(broken)}")
    if previous != staging:
        swap_serving_views(warehouse_dsn, staging, serving, tables)
        drop_old_staging(warehouse_dsn, serving, {staging, *([previous] if previous else [])})
    return PublishResult(
        staging_schema=staging, serving_schema=serving, tables=results, published=True
    )


def main() -> None:
    """Publish a rebuilt mart: publish_to_postgres.py <duckdb file> <slug> <table>..."""
    path, slug, *tables = sys.argv[1:]
    result = publish_version(
        os.environ["WAREHOUSE_DSN"],
        project_slug=slug,
        publication_id=uuid.uuid4(),
        duckdb_path=Path(path),
        tables=tables,
    )
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")


if __name__ == "__main__":
    main()

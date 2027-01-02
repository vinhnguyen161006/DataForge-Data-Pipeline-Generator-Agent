"""Dashboard provisioning against a real Metabase, skipped when none is configured."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING
from uuid import uuid4

import duckdb
import httpx
import pytest
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import select

from app.agents.schemas import CardSpec, DashboardPage, validate_design
from app.db.models import MetabaseObject, Project, User
from app.metabase.builder import build_dashboard
from app.metabase.client import MetabaseClient, MetabaseError
from app.publisher.postgres import publish_version, serving_schema_name
from tests.sales import sales_design

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

METABASE_URL = os.environ.get("DATAFORGE_TEST_METABASE_URL", "")
USER, PASSWORD = "admin@dataforge.local", "test-Metabase-Pa55"
CATALOG = {
    "fct_orders": {
        "order_id": "INTEGER",
        "customer_id": "VARCHAR",
        "order_date": "DATE",
        "amount": "DECIMAL(12,2)",
    },
    "dim_customer": {"customer_id": "VARCHAR", "city": "VARCHAR"},
}
MART = """
CREATE SCHEMA mart;
CREATE TABLE mart.dim_customer AS SELECT * FROM
  (VALUES ('1', 'Hue'), ('2', 'Hanoi')) t(customer_id, city);
CREATE TABLE mart.fct_orders AS SELECT * FROM (VALUES
  (1, '1', DATE '2026-01-05', 10.50::DECIMAL(12, 2)), (2, '2', DATE '2026-01-06', 5.25)
) t(order_id, customer_id, order_date, amount);
"""

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not METABASE_URL, reason="DATAFORGE_TEST_METABASE_URL is not set"),
]


async def test_retries_update_the_same_cards_and_dashboard(
    session_factory: async_sessionmaker[AsyncSession], database_url: str, tmp_path: Path
) -> None:
    dsn = database_url.replace("+asyncpg", "")
    slug = f"mb-{uuid4().hex[:8]}"
    path = tmp_path / "build.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute(MART)
    design = sales_design()
    count = design.metrics[0].model_copy(update={"name": "orders", "expression": "count(*)"})
    design.metrics.append(count)
    design.dashboard.metrics.append("orders")
    design.dashboard.cards[:0] = [
        CardSpec(
            key="orders_and_revenue",
            title="Orders and revenue by day",
            type="combo",
            metric="orders",
            second_metric="revenue",
            dimension="order_date",
        ),
        CardSpec(
            key="revenue_matrix",
            title="Revenue by day and city",
            type="heatmap",
            metric="revenue",
            dimension="order_date",
            second_dimension="city",
        ),
    ]
    design.dashboard.cards += [
        CardSpec(
            key="city_ranking",
            title="Cities",
            type="table",
            metric="revenue",
            dimension="city",
        ),
        CardSpec(
            key="city_scatter",
            title="Orders against revenue",
            type="scatter",
            metric="orders",
            second_metric="revenue",
            dimension="city",
        ),
    ]
    design.dashboard.pages = [
        DashboardPage(title="Overview", question="How much is sold?"),
        DashboardPage(title="Cities", question="Which city buys most?"),
    ]
    for card in design.dashboard.cards:
        card.page = "Cities" if "city" in card.key else "Overview"
    assert validate_design(design) == []
    publish_version(
        dsn,
        project_slug=slug,
        publication_id=uuid4(),
        duckdb_path=path,
        tables=sorted(design.mart_tables()),
    )
    async with session_factory.begin() as session:
        user = User(email=f"{slug}@example.com", password_hash=uuid4().hex)
        session.add(user)
        await session.flush()
        project = Project(slug=slug, name="Sales", created_by=user.id)
        session.add(project)
    parts = conninfo_to_dict(dsn)
    schema = serving_schema_name(slug)

    async with MetabaseClient(METABASE_URL, USER, PASSWORD) as client:
        await client.login()
        details = {
            "host": parts["host"],
            "port": int(parts.get("port") or 5432),
            "dbname": parts["dbname"],
            "user": parts["user"],
            "password": parts["password"],
        }
        database_id = await client.ensure_database(f"Warehouse {slug}", details)
        assert await client.ensure_database(f"Warehouse {slug}", details) == database_id

        async def build() -> str:
            return await build_dashboard(
                session_factory,
                client,
                project_id=project.id,
                project_name=project.name,
                design=design,
                catalog=CATALOG,
                database_id=database_id,
                serving_schema=schema,
            )

        async def objects() -> dict[tuple[str, str], int]:
            async with session_factory() as session:
                rows = await session.scalars(
                    select(MetabaseObject).where(MetabaseObject.project_id == project.id)
                )
                return {(row.kind, row.logical_key): row.metabase_id for row in rows}

        url = await build()
        first = await objects()
        assert len(first) == 8

        async with session_factory.begin() as session:
            forgotten = await session.scalar(
                select(MetabaseObject).where(
                    MetabaseObject.project_id == project.id,
                    MetabaseObject.logical_key == "revenue_by_day",
                )
            )
            await session.delete(forgotten)
        assert await build() == url
        assert await objects() == first

        dashboard_id = first["dashboard", "main"]
        tabs = await client.dashboard_tabs(dashboard_id)
        assert list(tabs) == ["Overview", "Cities", "Definitions"]
        revenue = first["card", "revenue_total"]
        dashcard_id = (await client.dashboard_cards(dashboard_id))[revenue]
        filtered = await client.client.post(
            f"/api/dashboard/{dashboard_id}/dashcard/{dashcard_id}/card/{revenue}/query",
            json={"parameters": [{"id": "city", "value": "Hue"}]},
        )
        assert filtered.json().get("data", filtered.json())["rows"] == [[10.5]], filtered.text
        assert len(await client.dashboard_cards(dashboard_id)) == 7

        design.dashboard.cards = [
            card for card in design.dashboard.cards if card.key != "revenue_by_city"
        ]
        assert await build() == url
        assert len(await client.dashboard_cards(dashboard_id)) == 6
        assert await client.dashboard_tabs(dashboard_id) == tabs
        assert not await client.exists("card", first["card", "revenue_by_city"])


async def test_a_broken_card_is_reported() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(202, json={"status": "failed", "error": "no such column"})

    async with MetabaseClient(
        "http://metabase", USER, PASSWORD, transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(MetabaseError, match="no such column"):
            await client.check_card(1)

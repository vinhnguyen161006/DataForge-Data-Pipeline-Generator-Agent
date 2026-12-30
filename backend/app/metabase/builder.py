import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.schemas import DataDesign
from app.db.models import MetabaseObject
from app.metabase.cards import CardQuery, Catalog, card_query, metabase_payload
from app.metabase.client import MetabaseClient
from app.metabase.layout import dashcards, parameters
from app.versioning import canonical_json_hash

CARD = "card"
DASHBOARD = "dashboard"
DASHBOARD_KEY = "main"


def serving_queries(design: DataDesign, catalog: Catalog, serving_schema: str) -> list[CardQuery]:
    marts = {name: columns for name, columns in catalog.items() if name in design.mart_tables()}
    return [
        card_query(
            design, card, marts, schema=serving_schema, dialect="postgres", with_filters=True
        )
        for card in design.dashboard.cards
    ]


async def upsert_object(
    factory: async_sessionmaker[AsyncSession],
    client: MetabaseClient,
    *,
    project_id: uuid.UUID,
    kind: str,
    key: str,
    spec: dict[str, Any],
) -> int:
    """Create or update one Metabase object by its logical key, never a second copy.

    The id is committed right after creation. If the process dies in between, the
    marker in the description lets the retry adopt the object it already created.
    """
    marker = f"dataforge:{project_id}:{key}"
    spec = {**spec, "description": marker}
    query = select(MetabaseObject).where(
        MetabaseObject.project_id == project_id,
        MetabaseObject.kind == kind,
        MetabaseObject.logical_key == key,
    )
    async with factory() as session:
        stored = await session.scalar(query)
    known = stored.metabase_id if stored else None
    if known is not None and not await client.exists(kind, known):
        known = None
    if known is None:
        known = await client.find_marked(kind, marker)
    object_id = await client.save(kind, known, spec)
    async with factory.begin() as session:
        stored = await session.scalar(query)
        if stored is None:
            stored = MetabaseObject(project_id=project_id, kind=kind, logical_key=key)
            session.add(stored)
        stored.metabase_id = object_id
        stored.spec_hash = canonical_json_hash(spec)
    return object_id


async def _archive_removed_cards(
    factory: async_sessionmaker[AsyncSession],
    client: MetabaseClient,
    project_id: uuid.UUID,
    keys: set[str],
) -> None:
    async with factory.begin() as session:
        removed = await session.scalars(
            select(MetabaseObject).where(
                MetabaseObject.project_id == project_id,
                MetabaseObject.kind == CARD,
                MetabaseObject.logical_key.not_in(keys),
            )
        )
        for stored in removed.all():
            if await client.exists(CARD, stored.metabase_id):
                await client.archive(CARD, stored.metabase_id)
            await session.delete(stored)


async def build_dashboard(
    factory: async_sessionmaker[AsyncSession],
    client: MetabaseClient,
    *,
    project_id: uuid.UUID,
    project_name: str,
    design: DataDesign,
    catalog: Catalog,
    database_id: int,
    serving_schema: str,
) -> str:
    """Sync metadata, upsert cards, verify every card query, upsert the dashboard (FR-15).

    Runs on its own without reloading data, and a retry updates the same objects.
    """
    await client.sync_tables(database_id, serving_schema, design.mart_tables())
    queries = serving_queries(design, catalog, serving_schema)
    card_ids = []
    for query in queries:
        card_id = await upsert_object(
            factory,
            client,
            project_id=project_id,
            kind=CARD,
            key=query.key,
            spec=metabase_payload(query, database_id),
        )
        await client.check_card(card_id)
        card_ids.append(card_id)
    dashboard_id = await upsert_object(
        factory,
        client,
        project_id=project_id,
        kind=DASHBOARD,
        key=DASHBOARD_KEY,
        spec={"name": project_name},
    )
    filters = [name for query in queries for name in query.filters]
    await client.save(
        DASHBOARD,
        dashboard_id,
        {
            "parameters": parameters(list(dict.fromkeys(filters))),
            "dashcards": dashcards(
                [query.model_dump() for query in queries],
                card_ids,
                await client.dashboard_cards(dashboard_id),
            ),
        },
    )
    await _archive_removed_cards(factory, client, project_id, {query.key for query in queries})
    return client.dashboard_url(dashboard_id)

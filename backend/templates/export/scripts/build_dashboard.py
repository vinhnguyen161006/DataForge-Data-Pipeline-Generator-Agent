"""Create or update the Metabase dashboard described in dashboard.json; safe to repeat."""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from dashboard_layout import dashcards, parameters
from metabase_client import MetabaseClient
from psycopg.conninfo import conninfo_to_dict

DASHBOARD_PATH = Path(__file__).resolve().parents[1] / "dashboard.json"


def warehouse_details() -> dict[str, Any]:
    parts = conninfo_to_dict(os.environ["WAREHOUSE_DSN"])
    return {
        "host": parts["host"],
        "port": int(parts.get("port") or 5432),
        "dbname": parts["dbname"],
        "user": os.environ["METABASE_READER_USER"],
        "password": os.environ["METABASE_READER_PASSWORD"],
    }


async def upsert(client: MetabaseClient, kind: str, marker: str, spec: dict[str, Any]) -> int:
    existing = await client.find_marked(kind, marker)
    return await client.save(kind, existing, {**spec, "description": marker})


async def main() -> None:
    bundle = json.loads(DASHBOARD_PATH.read_text(encoding="utf-8"))
    async with MetabaseClient(
        os.environ["METABASE_URL"],
        os.environ["METABASE_ADMIN_EMAIL"],
        os.environ["METABASE_ADMIN_PASSWORD"],
        public_url=os.environ.get("METABASE_PUBLIC_URL"),
    ) as client:
        await client.login()
        database_id = await client.ensure_database("Exported warehouse", warehouse_details())
        await client.sync_tables(database_id, bundle["schema"], set(bundle["tables"]))
        card_ids = []
        for card in bundle["cards"]:
            spec = card["spec"]
            spec["dataset_query"]["database"] = database_id
            marker = f"dataforge:{bundle['slug']}:{card['key']}"
            card_id = await upsert(client, "card", marker, spec)
            await client.check_card(card_id)
            card_ids.append(card_id)
        marker = f"dataforge:{bundle['slug']}:dashboard"
        dashboard_id = await upsert(client, "dashboard", marker, {"name": bundle["name"]})
        filters = list(dict.fromkeys(name for card in bundle["cards"] for name in card["filters"]))
        await client.save(
            "dashboard",
            dashboard_id,
            {
                "parameters": parameters(filters),
                "dashcards": dashcards(
                    bundle["cards"], card_ids, await client.dashboard_cards(dashboard_id)
                ),
            },
        )
        sys.stdout.write(client.dashboard_url(dashboard_id) + "\n")


if __name__ == "__main__":
    asyncio.run(main())

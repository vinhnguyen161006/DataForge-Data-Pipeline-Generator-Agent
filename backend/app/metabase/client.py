"""Metabase REST client. Imports nothing from the platform: the exported bundle ships it."""

import asyncio
from types import TracebackType
from typing import Any

import httpx

SYNC_POLL_SECONDS = 1.0
SYNC_ATTEMPTS = 60


class MetabaseError(RuntimeError):
    """Metabase answered, but the dashboard cannot be trusted."""


class MetabaseClient:
    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        *,
        public_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.user = user
        self.password = password
        self.public_url = (public_url or base_url).rstrip("/")
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=60.0, transport=transport
        )

    async def __aenter__(self) -> "MetabaseClient":
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.client.aclose()

    async def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        response = await self.client.request(method, path, json=body)
        response.raise_for_status()
        return response.json() if response.content else None

    async def login(self) -> None:
        """Log in, creating the admin account first on a brand-new Metabase."""
        properties = await self._call("GET", "/api/session/properties")
        if properties.get("has-user-setup"):
            session = await self._call(
                "POST", "/api/session", {"username": self.user, "password": self.password}
            )
        else:
            session = await self._call(
                "POST",
                "/api/setup",
                {
                    "token": properties["setup-token"],
                    "user": {
                        "email": self.user,
                        "password": self.password,
                        "first_name": "DataForge",
                        "last_name": "Admin",
                        "site_name": "DataForge",
                    },
                    "prefs": {"site_name": "DataForge", "allow_tracking": False},
                },
            )
        self.client.headers["X-Metabase-Session"] = session["id"]

    async def ensure_database(self, name: str, details: dict[str, Any]) -> int:
        """Register the warehouse with the read-only account, or refresh a known connection.

        The refresh matters after a password or host change; card ids stay valid.
        """
        spec = {"engine": "postgres", "name": name, "details": details}
        databases = (await self._call("GET", "/api/database"))["data"]
        for database in databases:
            if database["name"] == name:
                await self._call("PUT", f"/api/database/{database['id']}", spec)
                return int(database["id"])
        created = await self._call("POST", "/api/database", spec)
        return int(created["id"])

    async def sync_tables(self, database_id: int, schema: str, tables: set[str]) -> None:
        """Trigger a metadata sync and wait until Metabase knows every published table."""
        await self._call("POST", f"/api/database/{database_id}/sync_schema")
        for _ in range(SYNC_ATTEMPTS):
            metadata = await self._call("GET", f"/api/database/{database_id}?include=tables")
            known = {
                table["name"] for table in metadata.get("tables", []) if table["schema"] == schema
            }
            if tables <= known:
                return
            await asyncio.sleep(SYNC_POLL_SECONDS)
        raise MetabaseError(f"Metabase did not sync schema {schema} in time")

    async def exists(self, kind: str, object_id: int) -> bool:
        response = await self.client.get(f"/api/{kind}/{object_id}")
        if response.status_code == httpx.codes.NOT_FOUND:
            return False
        response.raise_for_status()
        return not response.json().get("archived", False)

    async def find_marked(self, kind: str, marker: str) -> int | None:
        """Find an object by its description marker, for one created just before a crash."""
        for item in await self._call("GET", f"/api/{kind}"):
            if item.get("description") == marker and not item.get("archived"):
                return int(item["id"])
        return None

    async def save(self, kind: str, object_id: int | None, spec: dict[str, Any]) -> int:
        if object_id is None:
            return int((await self._call("POST", f"/api/{kind}", spec))["id"])
        await self._call("PUT", f"/api/{kind}/{object_id}", spec)
        return object_id

    async def archive(self, kind: str, object_id: int) -> None:
        await self._call("PUT", f"/api/{kind}/{object_id}", {"archived": True})

    async def check_card(self, card_id: int) -> None:
        """Run the saved query of a card and fail unless Metabase completed it."""
        result = await self._call("POST", f"/api/card/{card_id}/query")
        if result.get("status") != "completed":
            raise MetabaseError(f"Card {card_id} failed: {result.get('error', 'unknown error')}")

    async def dashboard_cards(self, dashboard_id: int) -> dict[int, int]:
        """Map card ids to their existing dashcard ids."""
        dashboard = await self._call("GET", f"/api/dashboard/{dashboard_id}")
        return {
            item["card_id"]: item["id"] for item in dashboard["dashcards"] if item.get("card_id")
        }

    async def dashboard_tabs(self, dashboard_id: int) -> dict[str, int]:
        """Map tab names to their existing ids."""
        dashboard = await self._call("GET", f"/api/dashboard/{dashboard_id}")
        return {item["name"]: item["id"] for item in dashboard.get("tabs") or []}

    def dashboard_url(self, dashboard_id: int) -> str:
        return f"{self.public_url}/dashboard/{dashboard_id}"

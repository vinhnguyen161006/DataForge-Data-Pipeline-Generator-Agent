"""Drive the whole platform as users do: HTTP API, sandbox worker and publisher.

Only the LLM is scripted. Builds run in the real sandbox and publications write a real
PostgreSQL; the dashboard step needs a Metabase and is replaced when none is configured.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import psycopg

from app.agents.schemas import (
    CodegenOutput,
    DataDesign,
    GeneratedFile,
    ModelerOutput,
    OptimizerOutput,
    RewriteProposal,
)
from app.core.config import ApiSettings, PublisherSettings, WorkerSettings
from app.db.models import Job, JobQueue
from app.graph.context import GraphContext, make_graph_context
from app.jobs import queue
from app.publisher.postgres import drop_old_staging, serving_schema_name
from app.services.runs import deliver_finished_jobs
from tests.sales import SALES_CSV, sales_design, sales_files
from worker import lifecycle, publisher_main

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from httpx import AsyncClient, Response
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.agents.llm import StructuredLLM
    from app.agents.optimizer import ModelPerf
    from app.ingest.storage import Storage

SERVICE_TOKEN = "scheduler-token-for-tests"


@dataclass
class ScriptedLLM:
    """The three agents' answers; Codegen plays its versions in order and repeats the last.

    `rewrite` is a template around the SQL of whichever model was slowest.
    """

    design: DataDesign = field(default_factory=sales_design)
    versions: list[list[GeneratedFile]] = field(default_factory=lambda: [sales_files()])
    rewrite: str | None = None
    codegen_calls: list[dict[str, Any]] = field(default_factory=list)

    def context(
        self, factory: async_sessionmaker[AsyncSession], llm: StructuredLLM, settings: ApiSettings
    ) -> GraphContext:
        async def propose_design(**_: Any) -> ModelerOutput:
            return ModelerOutput(design=self.design)

        async def generate_code(**arguments: Any) -> CodegenOutput:
            self.codegen_calls.append(arguments)
            step = min(len(self.codegen_calls), len(self.versions)) - 1
            return CodegenOutput(files=self.versions[step])

        async def propose_rewrites(slowest: list[ModelPerf], _limit: int, /) -> OptimizerOutput:
            if self.rewrite is None:
                return OptimizerOutput(proposals=[])
            sql = self.rewrite.format(sql=slowest[0].compiled_sql)
            proposal = RewriteProposal(
                model_name=slowest[0].model_name, candidate_sql=sql, idea="scripted"
            )
            return OptimizerOutput(proposals=[proposal])

        return dataclasses.replace(
            make_graph_context(factory, llm, settings),
            propose_design=propose_design,
            generate_code=generate_code,
            propose_rewrites=propose_rewrites,
        )


@dataclass
class Platform:
    app: FastAPI
    client: AsyncClient
    storage: Storage
    warehouse_dsn: str
    metabase_url: str
    slug: str = field(default_factory=lambda: f"e2e-{uuid.uuid4().hex[:10]}")
    project_id: str = ""
    run_id: str = ""
    tokens: dict[str, str] = field(default_factory=dict)

    @property
    def factory(self) -> async_sessionmaker[AsyncSession]:
        factory: async_sessionmaker[AsyncSession] = self.app.state.sessionmaker
        return factory

    async def call(
        self, method: str, path: str, *, user: str = "engineer", expect: int = 200, **kwargs: Any
    ) -> Response:
        response = await self.client.request(
            method,
            f"/api/{path}",
            headers={"Authorization": f"Bearer {self.tokens[user]}"},
            **kwargs,
        )
        assert response.status_code == expect, response.text
        return response

    async def run_call(self, method: str, path: str = "", **kwargs: Any) -> Any:
        base = f"projects/{self.project_id}/runs/{self.run_id}"
        return (await self.call(method, f"{base}{path}", **kwargs)).json()

    async def register(self, user: str) -> None:
        email = f"{user}-{uuid.uuid4().hex[:10]}@example.com"
        response = await self.client.post(
            "/api/auth/register", json={"email": email, "password": uuid.uuid4().hex}
        )
        assert response.status_code == 200, response.text
        self.tokens[user] = response.json()["access_token"]
        if user == "reviewer":
            await self.call(
                "POST",
                f"projects/{self.project_id}/members",
                expect=204,
                json={"email": email, "role": "reviewer"},
            )

    async def create_project(self) -> None:
        await self.register("engineer")
        body = {"name": "Sales", "slug": self.slug}
        self.project_id = (await self.call("POST", "projects", json=body)).json()["id"]
        await self.register("reviewer")

    async def upload_batch(self, files: dict[str, str | bytes] | None = None) -> str:
        files = files or SALES_CSV
        base = f"projects/{self.project_id}/batches"
        body = {"required_files": sorted(files)}
        batch_id = (await self.call("POST", base, json=body)).json()["id"]
        for name, content in files.items():
            stored = (
                await self.call("POST", f"{base}/{batch_id}/files", files={"file": (name, content)})
            ).json()
            await self.call(
                "PUT",
                f"{base}/{batch_id}/files/{stored['id']}/read-config",
                json={"read_config": stored["read_config"]},
            )
        await self.call("POST", f"{base}/{batch_id}/ready")
        return str(batch_id)

    async def start(self, batch_id: str) -> dict[str, Any]:
        body = {"batch_id": batch_id, "request_text": "Revenue by day and city"}
        created = await self.call("POST", f"projects/{self.project_id}/runs", json=body)
        self.run_id = created.json()["id"]
        return await self.work()

    async def work(self) -> dict[str, Any]:
        """Run queued jobs and deliver their results until the run waits for a person."""
        while await self._run_one_job():
            await deliver_finished_jobs(
                self.factory, self.app.state.graph, self.app.state.graph_context
            )
        run: dict[str, Any] = await self.run_call("GET")
        return run

    async def _run_one_job(self) -> Job | None:
        for name in (JobQueue.SANDBOX, JobQueue.PUBLISHER):
            job = await queue.claim_next(
                self.factory, queue=name, worker_id="e2e", lease_seconds=120
            )
            if job is None:
                continue
            if name is JobQueue.SANDBOX:
                await lifecycle.execute_job(
                    self.factory,
                    self.storage,
                    WorkerSettings(_env_file=None, worker_id="e2e", lease_seconds=120),
                    job,
                    shutdown=asyncio.Event(),
                )
            else:
                await publisher_main.execute_job(
                    self.factory, self.storage, self.publisher_settings(), job
                )
            return job
        return None

    def publisher_settings(self) -> PublisherSettings:
        return PublisherSettings.model_validate(
            {
                "worker_id": "e2e",
                "warehouse_dsn": self.warehouse_dsn,
                "metabase_url": self.metabase_url,
                "metabase_password": "test-Metabase-Pa55",
                "metabase_database_name": f"Warehouse {self.warehouse_dsn.rsplit('/', 1)[-1]}",
                "metabase_reader_user": "dataforge",
                "metabase_reader_password": "dataforge",
            }
        )

    async def approve_design(self) -> dict[str, Any]:
        run = await self.run_call("GET")
        assert run["status"] == "waiting_design_approval", run
        await self.run_call(
            "POST",
            "/design-decision",
            json={
                "interrupt_id": run["interrupt_id"],
                "design_version_id": run["pending"]["design_version_id"],
                "decision": "approve",
            },
        )
        return await self.work()

    async def reach_code_gate(self) -> dict[str, Any]:
        """Create a project and bring its first run to the gate-2 decision."""
        await self.create_project()
        await self.start(await self.upload_batch())
        run = await self.approve_design()
        assert run["status"] == "waiting_code_approval", run
        return run

    async def decide_code(self, fingerprint: str, expect: int = 200, **kwargs: Any) -> Any:
        body = {"decision": "approve", "fingerprint": fingerprint, **kwargs.pop("body", {})}
        user = kwargs.pop("user", "reviewer")
        return await self.run_call("POST", "/code-decision", user=user, expect=expect, json=body)

    async def publish_first_version(self) -> dict[str, Any]:
        run = await self.reach_code_gate()
        await self.decide_code(run["pending"]["fingerprint"])
        run = await self.work()
        assert (run["status"], run["error"]) == ("published", None), run
        return run

    def query(self, statement: str) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.warehouse_dsn) as connection:
            schema = serving_schema_name(self.slug)
            return connection.execute(statement.format(mart=schema).encode()).fetchall()

    def drop_marts(self) -> None:
        schema = serving_schema_name(self.slug)
        drop_old_staging(self.warehouse_dsn, schema, set())
        with psycopg.connect(self.warehouse_dsn) as connection:
            connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE".encode())


def approved_pointer(platform: Platform) -> Path:
    return platform.storage.root / "projects" / platform.project_id / "approved/dag_config.json"

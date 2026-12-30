"""The mandatory acceptance scenarios, end to end with a scripted LLM (project guide section 11)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import uuid
import zipfile
from contextlib import asynccontextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import psycopg
import pytest
from asgi_lifespan import LifespanManager
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.agents.schemas import GeneratedFile
from app.compare.benchmark import is_faster
from app.core.config import get_api_settings
from app.db.checkpointer import open_postgres_checkpointer
from app.db.models import (
    Approval,
    MetabaseObject,
    PublishedVersion,
    RewriteAttempt,
)
from app.graph import optimize_nodes
from app.ingest.storage import Storage
from app.main import create_app
from tests.conftest import open_in_memory_checkpointer
from tests.platform_driver import SERVICE_TOKEN, Platform, ScriptedLLM, approved_pointer
from tests.sales import FCT_ORDERS, SALES_CSV, sales_files
from worker import publisher_main

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

    from app.main import CheckpointerFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(sys.platform != "linux", reason="Builds need the Linux sandbox"),
]

METABASE_URL = os.environ.get("DATAFORGE_TEST_METABASE_URL", "")
SILVER_ORDERS_COUNT = "SELECT count(*), sum(amount) FROM {mart}.fct_orders"
EDITED = FCT_ORDERS.replace("o.amount\n", "o.amount * 1 AS amount\n")
SCHEDULED_VERSION = "code_version_id"


@pytest.fixture
def script() -> ScriptedLLM:
    return ScriptedLLM()


@pytest.fixture
def environment(
    database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    monkeypatch.setenv("DATAFORGE_APP_DATABASE_URL", database_url)
    monkeypatch.setenv("DATAFORGE_CHECKPOINT_DATABASE_URL", database_url.replace("+asyncpg", ""))
    monkeypatch.setenv("DATAFORGE_STORAGE_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("DATAFORGE_SERVICE_TOKEN", SERVICE_TOKEN)
    monkeypatch.setenv("DATAFORGE_GITHUB_TOKEN", "")
    get_api_settings.cache_clear()
    if not METABASE_URL:

        async def no_metabase(*_: Any) -> dict[str, Any]:
            return {"dashboard_url": "http://metabase.invalid/dashboard/1"}

        monkeypatch.setitem(publisher_main.HANDLERS, "metabase_sync", no_metabase)
    yield
    get_api_settings.cache_clear()


@asynccontextmanager
async def open_platform(
    script: ScriptedLLM,
    database_url: str,
    data: Path,
    open_checkpointer: CheckpointerFactory = open_in_memory_checkpointer,
) -> AsyncIterator[Platform]:
    app = create_app(
        open_checkpointer=open_checkpointer,
        context_builder=lambda factory, llm: script.context(factory, llm, get_api_settings()),
    )
    async with (
        LifespanManager(app, startup_timeout=30),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield Platform(
            app=app,
            client=client,
            storage=Storage(data),
            warehouse_dsn=database_url.replace("+asyncpg", ""),
            metabase_url=METABASE_URL,
        )


@pytest.fixture
async def platform(
    script: ScriptedLLM, database_url: str, tmp_path: Path, environment: None
) -> AsyncIterator[Platform]:
    async with open_platform(script, database_url, tmp_path / "data") as driver:
        yield driver
        driver.drop_marts()


async def rows(platform: Platform, statement: Any) -> list[Any]:
    async with platform.factory() as session:
        return list((await session.scalars(statement)).all())


async def test_upload_to_dashboard(platform: Platform) -> None:
    run = await platform.reach_code_gate()
    evidence = await platform.run_call("GET", "/evidence")
    assert evidence["passed"] is True
    assert evidence["fingerprint"] == run["pending"]["fingerprint"]
    assert {test["status"] for test in evidence["report"]["tests"]} == {"pass"}
    await platform.decide_code(evidence["fingerprint"], expect=403, user="engineer")

    await platform.decide_code(evidence["fingerprint"])
    run = await platform.work()

    assert (run["status"], run["error"]) == ("published", None)
    assert platform.query(SILVER_ORDERS_COUNT) == [(3, pytest.approx(35.75))]
    evidence = await platform.run_call("GET", "/evidence")
    assert "/dashboard/" in evidence["dashboard_url"]
    approvals = await rows(
        platform,
        select(Approval).where(Approval.project_id == uuid.UUID(platform.project_id)),
    )
    assert {item.gate.value: item.independent_review for item in approvals}["code"] is True


async def test_faster_rewrite_with_another_result_is_not_kept(
    platform: Platform, script: ScriptedLLM
) -> None:
    script.rewrite = "{sql} LIMIT 0"
    await platform.reach_code_gate()
    attempts = await rows(
        platform, select(RewriteAttempt).where(RewriteAttempt.run_id == uuid.UUID(platform.run_id))
    )
    wrong = [item for item in attempts if item.evidence["source"] == "llm"]
    assert [item.decision for item in wrong] == ["wrong_result"]
    code = await platform.run_call("GET", "/code")
    contents = {item["path"]: item["content"] for item in code["files"]}
    assert {item.path: contents[item.path] for item in sales_files()} == {
        item.path: item.content for item in sales_files()
    }


async def test_kept_rewrite_is_rebuilt_as_a_new_version(
    platform: Platform, script: ScriptedLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    measured = is_faster

    def always_faster(*arguments: Any) -> Any:
        return measured(*arguments).model_copy(update={"faster": True})

    monkeypatch.setattr(optimize_nodes, "is_faster", always_faster)
    script.rewrite = "SELECT * FROM ({sql}) AS original"
    run = await platform.reach_code_gate()
    assert (run["pending"]["version"], run["pending"]["origin"]) == (2, "optimizer")
    evidence = await platform.run_call("GET", "/evidence")
    assert evidence["passed"] is True
    assert evidence["baseline"]["succeeded"] is True


async def test_returned_code_goes_back_to_codegen_with_the_comment(
    platform: Platform, script: ScriptedLLM
) -> None:
    files = sales_files()
    changed = [
        GeneratedFile(path=item.path, content=item.content.replace(FCT_ORDERS, EDITED))
        for item in files
    ]
    script.versions = [files, changed]
    run = await platform.reach_code_gate()
    returned = {"decision": "return", "comment": "Use the net amount"}
    await platform.decide_code(run["pending"]["fingerprint"], body=returned)
    run = await platform.work()
    assert run["status"] == "waiting_code_approval"
    assert run["pending"]["version"] == 2
    assert script.codegen_calls[1]["reviewer_feedback"] == "Use the net amount"


async def test_edit_after_approval_needs_new_tests_and_a_new_approval(platform: Platform) -> None:
    await platform.publish_first_version()
    first = await platform.run_call("GET", "/evidence")
    zip_path = f"projects/{platform.project_id}/runs/{platform.run_id}/export/zip"
    approved_zip = (await platform.call("GET", zip_path)).content

    edit = [{"path": "models/mart/fct_orders.sql", "content": EDITED}]
    await platform.run_call("PUT", "/code", json=edit)
    run = await platform.work()

    assert run["status"] == "waiting_code_approval"
    assert run["pending"]["fingerprint"] != first["fingerprint"]
    assert (run["pending"]["version"], run["pending"]["origin"]) == (2, "user_edit")
    await platform.decide_code(first["fingerprint"], expect=409)
    assert (await platform.call("GET", zip_path)).content == approved_zip

    await platform.decide_code(run["pending"]["fingerprint"])
    assert (await platform.work())["status"] == "published"
    assert (await platform.call("GET", zip_path)).content != approved_zip
    published = await rows(
        platform,
        select(PublishedVersion).where(
            PublishedVersion.project_id == uuid.UUID(platform.project_id)
        ),
    )
    assert sorted(item.is_current for item in published) == [False, True]


async def test_backend_restart_keeps_the_pending_code_review(
    script: ScriptedLLM, database_url: str, tmp_path: Path, environment: None
) -> None:
    """FR-21 at gate 2: a new process offers the same decision and can publish it."""
    postgres = partial(open_platform, script, database_url, tmp_path / "data")
    async with postgres(open_postgres_checkpointer) as before:
        waiting = await before.reach_code_gate()

    async with postgres(open_postgres_checkpointer) as after:
        restarted = replace(before, app=after.app, client=after.client)
        run = await restarted.run_call("GET")
        assert (run["status"], run["interrupt_id"], run["pending"]) == (
            "waiting_code_approval",
            waiting["interrupt_id"],
            waiting["pending"],
        )
        await restarted.decide_code(run["pending"]["fingerprint"])
        assert (await restarted.work())["status"] == "published"
        restarted.drop_marts()


async def test_failing_edit_cannot_be_approved(platform: Platform) -> None:
    await platform.reach_code_gate()
    broken = EDITED.replace("o.amount * 1", "-o.amount")
    await platform.run_call(
        "PUT", "/code", json=[{"path": "models/mart/fct_orders.sql", "content": broken}]
    )
    run = await platform.work()
    assert run["pending"]["passed"] is False
    await platform.decide_code(run["pending"]["fingerprint"], expect=422)


async def test_same_batch_twice_does_not_duplicate_rows(platform: Platform) -> None:
    await platform.create_project()
    batch_id = await platform.upload_batch()
    for _ in range(2):
        await platform.start(batch_id)
        run = await platform.approve_design()
        await platform.decide_code(run["pending"]["fingerprint"])
        assert (await platform.work())["status"] == "published"
        assert platform.query(SILVER_ORDERS_COUNT) == [(3, pytest.approx(35.75))]
    kinds = await rows(
        platform,
        select(MetabaseObject.kind).where(
            MetabaseObject.project_id == uuid.UUID(platform.project_id)
        ),
    )
    assert sorted(kinds) == (["card", "card", "card", "dashboard"] if METABASE_URL else [])


async def test_dashboard_retry_does_not_publish_again(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> dict[str, Any]:
        raise RuntimeError("Metabase rejected the card")

    with monkeypatch.context() as patch:
        patch.setitem(publisher_main.HANDLERS, "metabase_sync", broken)
        run = await platform.reach_code_gate()
        await platform.decide_code(run["pending"]["fingerprint"])
        run = await platform.work()
    assert (run["status"], run["current_step"]) == ("failed", "dashboard")
    await platform.run_call("POST", "/dashboard/retry")
    assert (await platform.work())["status"] == "published"
    published = select(func.count(PublishedVersion.id)).where(
        PublishedVersion.project_id == uuid.UUID(platform.project_id)
    )
    assert await rows(platform, published) == [1]


async def test_failed_publication_keeps_the_served_version_and_can_be_retried(
    platform: Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> dict[str, Any]:
        raise RuntimeError("disk full")

    await platform.publish_first_version()
    edit = [{"path": "models/mart/fct_orders.sql", "content": EDITED}]
    await platform.run_call("PUT", "/code", json=edit)
    run = await platform.work()
    with monkeypatch.context() as patch:
        patch.setitem(publisher_main.HANDLERS, "publish", broken)
        await platform.decide_code(run["pending"]["fingerprint"])
        run = await platform.work()
    assert (run["status"], run["current_step"]) == ("failed", "publish")
    assert platform.query(SILVER_ORDERS_COUNT) == [(3, pytest.approx(35.75))]
    await platform.run_call("POST", "/publish/retry")
    assert (await platform.work())["status"] == "published"


async def schedule_call(platform: Platform, method: str, path: str, **kwargs: Any) -> Any:
    response = await platform.client.request(
        method,
        f"/api/pipelines/{platform.project_id}/{path}",
        headers={"Authorization": f"Bearer {SERVICE_TOKEN}"},
        **kwargs,
    )
    assert response.is_success, response.text
    return response.json()


def airflow_build(platform: Platform, batch_id: str) -> None:
    """Run the build task of the real DAG file with this environment's dbt."""
    script = Path(__file__).with_name("airflow_task_runner.py")
    config = approved_pointer(platform).read_text(encoding="utf-8")
    subprocess.run(
        [sys.executable, str(script), config, batch_id, str(platform.storage.root)],
        check=True,
        env={
            **os.environ,
            "DATAFORGE_DATA_ROOT": "/nonexistent",
            "DATAFORGE_DBT_BIN": str(Path(sys.executable).with_name("dbt")),
        },
    )


async def test_scheduled_batch_replaces_the_snapshot_once(platform: Platform) -> None:
    unauthorized = await platform.client.get(f"/api/pipelines/{uuid.uuid4()}/next-batch")
    assert unauthorized.status_code == 401
    await platform.publish_first_version()
    version = json.loads(approved_pointer(platform).read_text())[SCHEDULED_VERSION]
    assert await schedule_call(platform, "GET", "next-batch") == {
        "status": "none",
        "batch_id": None,
    }

    orders = "order_id,customer_id,order_date,amount\n9,00002,2026-02-01,7.00\n"
    batch_id = await platform.upload_batch({**SALES_CSV, "orders.csv": orders})
    found = await schedule_call(platform, "GET", "next-batch")
    assert found == {"status": "ready", "batch_id": batch_id}
    airflow_build(platform, batch_id)
    body = {"batch_id": batch_id, "code_version_id": version}
    job = await schedule_call(platform, "POST", "publications", json=body)
    again = await schedule_call(platform, "POST", "publications", json=body)
    assert again["job_id"] == job["job_id"]
    await platform.work()

    done = await schedule_call(platform, "GET", f"publications/{job['job_id']}")
    assert (done["status"], done["error"]) == ("succeeded", None)
    assert platform.query(SILVER_ORDERS_COUNT) == [(1, pytest.approx(7))]
    assert (await schedule_call(platform, "GET", "next-batch"))["status"] == "none"


async def test_scheduled_batch_with_failing_tests_or_new_schema_is_not_published(
    platform: Platform,
) -> None:
    await platform.publish_first_version()
    version = json.loads(approved_pointer(platform).read_text())[SCHEDULED_VERSION]
    negative = "order_id,customer_id,order_date,amount\n9,00002,2026-02-01,-7.00\n"
    batch_id = await platform.upload_batch({**SALES_CSV, "orders.csv": negative})
    with pytest.raises(subprocess.CalledProcessError):
        airflow_build(platform, batch_id)
    body = {"batch_id": batch_id, "code_version_id": version}
    job = await schedule_call(platform, "POST", "publications", json=body)
    await platform.work()
    refused = await schedule_call(platform, "GET", f"publications/{job['job_id']}")
    assert refused["status"] == "failed"
    assert "did not pass every test" in refused["error"]
    assert platform.query(SILVER_ORDERS_COUNT) == [(3, pytest.approx(35.75))]

    renamed = "order_id,customer_id,order_date,total\n9,00002,2026-02-01,7.00\n"
    await platform.upload_batch({**SALES_CSV, "orders.csv": renamed})
    assert (await schedule_call(platform, "GET", "next-batch"))["status"] == "schema_changed"


def rebuild(bundle: Path, steps: list[str], warehouse_dsn: str) -> None:
    subprocess.run(
        [sys.executable, "scripts/run_pipeline.py", *steps],
        cwd=bundle,
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(bundle),
            "WAREHOUSE_DSN": warehouse_dsn,
            "METABASE_URL": METABASE_URL,
            "METABASE_ADMIN_EMAIL": "admin@dataforge.local",
            "METABASE_ADMIN_PASSWORD": "test-Metabase-Pa55",
            "METABASE_READER_USER": "dataforge",
            "METABASE_READER_PASSWORD": "dataforge",
        },
    )


async def test_exported_zip_rebuilds_without_the_platform(
    platform: Platform, tmp_path: Path
) -> None:
    """Unpack into an empty directory and rebuild with only the bundle, CSVs and services."""
    await platform.publish_first_version()
    zip_path = f"projects/{platform.project_id}/runs/{platform.run_id}/export/zip"
    content = (await platform.call("GET", zip_path)).content
    assert (await platform.call("GET", zip_path)).content == content
    bundle = tmp_path / "clean"
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        archive.extractall(bundle)
    manifest = json.loads((bundle / "manifest.json").read_text())
    unpacked = {path.relative_to(bundle).as_posix() for path in bundle.rglob("*") if path.is_file()}
    assert set(manifest["files"]) | {"manifest.json"} == unpacked
    raw = bundle / "data" / "raw"
    raw.mkdir(parents=True)
    for name, text in SALES_CSV.items():
        (raw / name).write_text(str(text))
    platform.drop_marts()

    steps = ["build", "publish", *(["dashboard"] if METABASE_URL else [])]
    for _ in range(2):
        await asyncio.to_thread(rebuild, bundle, steps, platform.warehouse_dsn)
        assert platform.query(SILVER_ORDERS_COUNT) == [(3, pytest.approx(35.75))]


async def test_pull_request_needs_a_token_and_an_approval(platform: Platform) -> None:
    await platform.reach_code_gate()
    path = f"projects/{platform.project_id}/runs/{platform.run_id}/export"
    await platform.call("GET", f"{path}/zip", expect=409)
    body = {"owner": "acme", "repo": "warehouse"}
    await platform.call("POST", f"{path}/pull-request", json=body, expect=503)


def test_migrations_round_trip(database_url: str) -> None:
    """Upgrade, downgrade and upgrade again on an empty database."""
    name = f"migrations_{uuid.uuid4().hex[:10]}"
    server, _, _ = database_url.rpartition("/")
    admin = database_url.replace("+asyncpg", "")
    with psycopg.connect(admin, autocommit=True) as connection:
        connection.execute(f"CREATE DATABASE {name}".encode())
    try:
        for arguments in (["upgrade", "head"], ["downgrade", "base"], ["upgrade", "head"]):
            subprocess.run(
                [sys.executable, "-m", "alembic", *arguments],
                check=True,
                env={**os.environ, "DATAFORGE_APP_DATABASE_URL": f"{server}/{name}"},
            )
    finally:
        with psycopg.connect(admin, autocommit=True) as connection:
            connection.execute(f"DROP DATABASE {name} WITH (FORCE)".encode())

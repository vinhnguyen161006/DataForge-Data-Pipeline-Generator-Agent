"""The publisher keeps its lease through database blips and retries temporary failures."""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import PublisherSettings
from app.db.models import Job
from app.ingest.storage import Storage
from app.jobs import queue
from app.jobs.kinds import PUBLISH_JOB_KIND
from worker import publisher_main


def server_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://metabase.test/api/session/properties")
    return httpx.HTTPStatusError(
        f"Server answered {status}", request=request, response=httpx.Response(status)
    )


async def run_job(handler: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker()
    settings = PublisherSettings(_env_file=None, lease_seconds=1)
    monkeypatch.setitem(publisher_main.HANDLERS, PUBLISH_JOB_KIND, handler)
    job = Job(id=uuid4(), kind=PUBLISH_JOB_KIND, attempts=1)
    await publisher_main.execute_job(factory, Storage(tmp_path), settings, job)


async def test_lease_renewal_survives_a_database_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    renewed = asyncio.Event()
    calls = 0

    async def heartbeat(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OperationalError("UPDATE jobs", {}, ConnectionError("connection reset"))
        renewed.set()

    async def slow_publish(*args: Any) -> dict[str, Any]:
        await asyncio.wait_for(renewed.wait(), 3)
        return {"published": True}

    complete = AsyncMock()
    monkeypatch.setattr(queue, "heartbeat", heartbeat)
    monkeypatch.setattr(queue, "complete", complete)
    monkeypatch.setattr(queue, "fail", AsyncMock())
    await run_job(slow_publish, monkeypatch, tmp_path)
    complete.assert_awaited_once()


@pytest.mark.parametrize(
    ("error", "retryable"),
    [
        (server_error(503), True),
        (httpx.ConnectError("refused"), True),
        (server_error(400), False),
        (ValueError("bad design"), False),
    ],
)
async def test_only_temporary_failures_are_retried(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception, retryable: bool
) -> None:
    fail = AsyncMock()
    monkeypatch.setattr(queue, "fail", fail)
    await run_job(AsyncMock(side_effect=error), monkeypatch, tmp_path)
    assert fail.await_args is not None
    assert fail.await_args.kwargs["retryable"] is retryable

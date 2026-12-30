"""Poll the publisher queue; this is the only process with warehouse and Metabase access."""

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import psycopg
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import PublisherSettings
from app.core.logging import configure_logging
from app.db.models import Job, JobQueue
from app.db.session import make_engine, make_sessionmaker
from app.graph.release_nodes import DASHBOARD_JOB_KIND, PUBLISH_JOB_KIND
from app.ingest.storage import Storage
from app.jobs import queue
from app.services.pipelines import SCHEDULED_PUBLISH_KIND
from worker.lifecycle import wait_for_stop
from worker.publishing import publish, sync_dashboard

logger = logging.getLogger(__name__)

Handler = Callable[
    [async_sessionmaker[AsyncSession], Storage, PublisherSettings, Job], Awaitable[dict[str, Any]]
]
HANDLERS: dict[str, Handler] = {
    PUBLISH_JOB_KIND: publish,
    SCHEDULED_PUBLISH_KIND: publish,
    DASHBOARD_JOB_KIND: sync_dashboard,
}
TEMPORARY_ERRORS = (psycopg.OperationalError, httpx.TransportError)
RETRY_DELAYS = 3


async def _renew_lease(
    factory: async_sessionmaker[AsyncSession], settings: PublisherSettings, job: Job
) -> None:
    while True:
        await asyncio.sleep(settings.lease_seconds / RETRY_DELAYS)
        await queue.heartbeat(
            factory,
            job.id,
            worker_id=settings.worker_id,
            attempt=job.attempts,
            lease_seconds=settings.lease_seconds,
        )


async def execute_job(
    factory: async_sessionmaker[AsyncSession],
    storage: Storage,
    settings: PublisherSettings,
    job: Job,
) -> None:
    """Run one job under a renewed lease and record its outcome.

    Every step is idempotent, so a lost lease or a crash is repaired by the next attempt.
    """
    owner: dict[str, Any] = {"worker_id": settings.worker_id, "attempt": job.attempts}
    fields = {"job_id": str(job.id), "kind": job.kind, "attempt": job.attempts}
    lease = asyncio.create_task(_renew_lease(factory, settings, job))
    try:
        result = await HANDLERS[job.kind](factory, storage, settings, job)
    except Exception as exc:
        logger.exception("Publisher job failed", extra=fields)
        await queue.fail(
            factory,
            job.id,
            f"{type(exc).__name__}: {exc}"[:2000],
            retryable=isinstance(exc, TEMPORARY_ERRORS),
            **owner,
        )
    else:
        await queue.complete(factory, job.id, result, **owner)
        logger.info("Publisher job completed", extra=fields)
    finally:
        lease.cancel()


async def poll_jobs(
    factory: async_sessionmaker[AsyncSession],
    storage: Storage,
    settings: PublisherSettings,
    *,
    shutdown: asyncio.Event,
) -> None:
    while not shutdown.is_set():
        try:
            await queue.reclaim_expired(factory, JobQueue.PUBLISHER)
            job = await queue.claim_next(
                factory,
                queue=JobQueue.PUBLISHER,
                worker_id=settings.worker_id,
                lease_seconds=settings.lease_seconds,
            )
            if job is not None:
                await execute_job(factory, storage, settings, job)
                continue
        except (SQLAlchemyError, TimeoutError, queue.JobOwnershipLostError):
            logger.warning("Publisher queue unavailable; retrying after poll interval")
        await wait_for_stop(shutdown, settings.poll_interval_seconds)


async def run_forever(settings: PublisherSettings) -> None:
    configure_logging(settings.log_level)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    engine = make_engine(settings.app_database_url)
    try:
        await poll_jobs(
            make_sessionmaker(engine), Storage(settings.storage_root), settings, shutdown=stop
        )
    finally:
        await engine.dispose()


def main() -> None:
    asyncio.run(run_forever(PublisherSettings()))


if __name__ == "__main__":
    main()

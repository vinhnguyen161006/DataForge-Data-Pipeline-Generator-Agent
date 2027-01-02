"""Shared pattern for nodes that wait on a worker job."""

import uuid
from typing import Any

from langgraph.runtime import Runtime
from langgraph.types import interrupt

from app.db.models import JobQueue
from app.graph.context import GraphContext
from app.graph.interrupts import JobOutcome, JobWait
from app.graph.state import PipelineState
from app.jobs import queue


async def enqueue_job(
    runtime: Runtime[GraphContext],
    state: PipelineState,
    *,
    kind: str,
    key: str,
    payload: dict[str, Any],
    job_queue: JobQueue = JobQueue.SANDBOX,
    serial_key: str | None = None,
) -> uuid.UUID:
    """Commit one job per key; a node that re-runs on resume finds the same job again."""
    async with runtime.context.sessionmaker.begin() as session:
        job = await queue.enqueue(
            session,
            queue=job_queue,
            kind=kind,
            payload=payload,
            run_id=uuid.UUID(state["run_id"]),
            serial_key=serial_key,
            idempotency_key=key,
        )
        return job.id


def wait_for_job(job_id: uuid.UUID, kind: str) -> JobOutcome:
    wait = JobWait(job_id=job_id, job_kind=kind)
    outcome = JobOutcome.model_validate(interrupt(wait.model_dump(mode="json")))
    if outcome.job_id != job_id:
        raise ValueError("The delivered outcome does not match the awaited job")
    return outcome


def consumed(state: PipelineState, job_id: uuid.UUID) -> list[str]:
    """Acknowledge a delivered job so the delivery loop never hands it over twice."""
    return [*state.get("consumed_job_ids", []), str(job_id)]

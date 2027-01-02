"""Resolve the inputs of a generated-code job from live ownership in the parent process."""

from __future__ import annotations

from datetime import UTC
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.db.models import CodeVersion, Job, JobQueue, JobStatus, PipelineRun
from app.jobs.kinds import BENCHMARK_JOB_KIND, DBT_BUILD_JOB_KIND
from app.jobs.queue import JobOwnershipLostError
from app.jobs.reports import RewriteTask
from app.services.batches import assert_batch_ready
from worker.build_protocol import DATABASE_NAME, SandboxJob
from worker.profile_protocol import ProfileIdentity

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.ingest.storage import Storage


class BenchmarkPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code_version_id: UUID
    build_job_id: UUID
    tasks: list[RewriteTask]
    repeats: int
    max_seconds: int


def build_workspace(storage: Storage, run: PipelineRun, job: Job) -> Path:
    """Locate the workspace of the attempt that finished a job."""
    return storage.workspace_dir(run.project_id, run.id, job.id) / f"attempt-{job.attempts:04d}"


async def prepare_sandbox_job(
    session: AsyncSession, storage: Storage, *, job_id: UUID, worker_id: str, attempt: int
) -> SandboxJob:
    job = await session.scalar(
        select(Job).where(
            Job.id == job_id,
            Job.queue == JobQueue.SANDBOX,
            Job.kind.in_([DBT_BUILD_JOB_KIND, BENCHMARK_JOB_KIND]),
            Job.status == JobStatus.RUNNING,
            Job.locked_by == worker_id,
            Job.attempts == attempt,
            Job.lease_expires_at > func.clock_timestamp(),
        )
    )
    if job is None:
        raise JobOwnershipLostError("No live build job is owned by this worker and attempt")
    run = await session.get(PipelineRun, job.run_id) if job.run_id else None
    code = await session.get(CodeVersion, UUID(job.payload["code_version_id"]))
    if run is None or code is None or code.run_id != run.id:
        raise ValueError("The build job does not match a code version of its run")
    manifest = await assert_batch_ready(
        session, storage, project_id=run.project_id, batch_id=run.batch_id
    )
    source = job
    extra: dict[str, object] = {}
    if job.kind == BENCHMARK_JOB_KIND:
        payload = BenchmarkPayload.model_validate(job.payload)
        build = await session.get(Job, payload.build_job_id)
        if (
            build is None
            or build.run_id != run.id
            or build.kind != DBT_BUILD_JOB_KIND
            or build.status is not JobStatus.SUCCEEDED
            or build.payload["code_version_id"] != str(code.id)
        ):
            raise ValueError("The benchmark needs a finished build of the same code version")
        source = build
        extra = {
            "build_database": str(build_workspace(storage, run, build) / DATABASE_NAME),
            "tasks": payload.tasks,
            "repeats": payload.repeats,
            "max_seconds": payload.max_seconds,
        }
    return SandboxJob.model_validate(
        {
            "identity": ProfileIdentity(
                project_id=run.project_id,
                batch_id=run.batch_id,
                run_id=run.id,
                job_id=job.id,
                attempt=attempt,
            ),
            "code_version_id": code.id,
            "code_dir": code.storage_path,
            "code_hash": code.code_hash,
            "tests_hash": code.tests_hash,
            "manifest": manifest,
            "variables": {
                "batch_id": str(run.batch_id),
                "loaded_at": source.created_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),
            },
            **extra,
        }
    )

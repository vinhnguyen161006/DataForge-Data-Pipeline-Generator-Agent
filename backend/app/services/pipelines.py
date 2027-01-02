"""Hand an approved version to Airflow and accept the batches it runs on schedule (FR-16)."""

import os
import shutil
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.codegen.project import DagConfig
from app.db.models import (
    Batch,
    BatchStatus,
    CodeVersion,
    Job,
    JobQueue,
    JobStatus,
    PublishedVersion,
)
from app.ingest.storage import Storage
from app.jobs import queue
from app.jobs.kinds import SCHEDULED_PUBLISH_JOB_KIND
from app.services.approvals import read_verified_tree
from app.services.batches import check_schema_unchanged

POINTER_NAME = "dag_config.json"


class PipelineError(Exception):
    """A scheduled request does not match the approved pipeline."""


def scheduled_dir(storage: Storage, project_id: uuid.UUID, batch_id: uuid.UUID) -> Path:
    return storage.root / "projects" / str(project_id) / "scheduled" / str(batch_id)


def register_approved(storage: Storage, project_id: uuid.UUID, code: CodeVersion) -> None:
    """Copy the published version for Airflow, then switch the DAG pointer to it atomically.

    The DAG file reads only the pointer, so exactly one version per project is scheduled.
    """
    source = Path(code.storage_path)
    read_verified_tree(code)
    target = storage.checked_path(storage.approved_dir(project_id, code.id))
    if not target.exists():
        partial = target.with_name(f".{target.name}.{uuid.uuid4().hex}.part")
        shutil.copytree(source, partial)
        os.replace(partial, target)
    config = DagConfig.model_validate_json((target / POINTER_NAME).read_bytes())
    storage.write_pointer(target.parent / POINTER_NAME, config.model_dump_json(indent=2).encode())


async def current_publication(session: AsyncSession, project_id: uuid.UUID) -> PublishedVersion:
    published = await session.scalar(
        select(PublishedVersion).where(
            PublishedVersion.project_id == project_id, PublishedVersion.is_current.is_(True)
        )
    )
    if published is None:
        raise PipelineError("The project has no published version")
    return published


async def next_batch(
    session: AsyncSession, storage: Storage, project_id: uuid.UUID
) -> Batch | None:
    """Return the newest READY batch the current pipeline has not published yet.

    Only complete batches become READY. A snapshot replaces everything, so older
    batches are skipped. A changed schema raises and waits for the Engineer (FR-17).
    """
    published = await current_publication(session, project_id)
    batch = await session.scalar(
        select(Batch)
        .where(Batch.project_id == project_id, Batch.status == BatchStatus.READY)
        .order_by(Batch.created_at.desc(), Batch.id.desc())
        .limit(1)
    )
    if batch is None or batch.id == published.batch_id:
        return None
    current = await session.get_one(Batch, published.batch_id)
    if batch.created_at <= current.created_at:
        return None
    pointer = storage.approved_dir(project_id, published.code_version_id).parent / POINTER_NAME
    config = DagConfig.model_validate_json(pointer.read_bytes())
    check_schema_unchanged(batch, config.schema_fingerprint)
    return batch


async def request_publication(
    session: AsyncSession, *, project_id: uuid.UUID, batch_id: uuid.UUID, code_version_id: uuid.UUID
) -> Job:
    """Queue the publication of a scheduled build; the same batch is queued once.

    A failed publication may be requested again, which gives it a new key.
    """
    published = await current_publication(session, project_id)
    if published.code_version_id != code_version_id:
        raise PipelineError("Another version was published in the meantime")
    key = f"{SCHEDULED_PUBLISH_JOB_KIND}:{code_version_id}:{batch_id}"
    failures = len(
        (
            await session.scalars(
                select(Job.id).where(
                    Job.idempotency_key.startswith(key), Job.status == JobStatus.FAILED
                )
            )
        ).all()
    )
    return await queue.enqueue(
        session,
        queue=JobQueue.PUBLISHER,
        kind=SCHEDULED_PUBLISH_JOB_KIND,
        payload={"approval_id": str(published.approval_id), "batch_id": str(batch_id)},
        serial_key=f"publish:{project_id}",
        idempotency_key=f"{key}:{failures}",
    )

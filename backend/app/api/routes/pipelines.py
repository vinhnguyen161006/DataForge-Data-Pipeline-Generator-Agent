"""Service endpoints the fixed Airflow DAG calls; users never reach them."""

import secrets
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from app.api.deps import SessionDep
from app.core.config import get_api_settings
from app.db.models import Job, JobStatus
from app.ingest.storage import Storage
from app.services import pipelines
from app.services.batches import SchemaChangedError


async def require_service_token(authorization: Annotated[str, Header()] = "") -> None:
    """Accept only the shared scheduler token; an empty setting disables these routes."""
    expected = get_api_settings().service_token.get_secret_value()
    supplied = authorization.removeprefix("Bearer ")
    if not expected or not secrets.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="A valid service token is required")


router = APIRouter(
    prefix="/pipelines/{project_id}",
    tags=["pipelines"],
    dependencies=[Depends(require_service_token)],
)


class NextBatchOut(BaseModel):
    status: Literal["ready", "none", "schema_changed"]
    batch_id: uuid.UUID | None = None


class PublicationRequest(BaseModel):
    batch_id: uuid.UUID
    code_version_id: uuid.UUID


class PublicationOut(BaseModel):
    job_id: uuid.UUID
    status: JobStatus
    error: str | None


@router.get("/next-batch", response_model=NextBatchOut)
async def next_batch(project_id: uuid.UUID, session: SessionDep) -> NextBatchOut:
    """Tell the scheduler which complete batch to run, or why it must stop."""
    storage = Storage(get_api_settings().storage_root)
    try:
        batch = await pipelines.next_batch(session, storage, project_id)
    except SchemaChangedError:
        return NextBatchOut(status="schema_changed")
    except pipelines.PipelineError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return NextBatchOut(status="ready", batch_id=batch.id) if batch else NextBatchOut(status="none")


@router.post("/publications", response_model=PublicationOut, status_code=202)
async def request_publication(
    project_id: uuid.UUID, body: PublicationRequest, session: SessionDep
) -> PublicationOut:
    try:
        job = await pipelines.request_publication(
            session,
            project_id=project_id,
            batch_id=body.batch_id,
            code_version_id=body.code_version_id,
        )
    except pipelines.PipelineError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return PublicationOut(job_id=job.id, status=job.status, error=job.last_error)


@router.get("/publications/{job_id}", response_model=PublicationOut)
async def get_publication(
    project_id: uuid.UUID, job_id: uuid.UUID, session: SessionDep
) -> PublicationOut:
    job = await session.get(Job, job_id)
    if job is None or job.serial_key != f"publish:{project_id}":
        raise HTTPException(status_code=404, detail="Publication not found in this project")
    return PublicationOut(job_id=job.id, status=job.status, error=job.last_error)

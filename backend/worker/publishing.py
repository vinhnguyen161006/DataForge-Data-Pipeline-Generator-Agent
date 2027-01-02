"""Publisher job kinds: load an approved mart and provision its dashboard."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import TYPE_CHECKING, Any

from psycopg.conninfo import conninfo_to_dict
from sqlalchemy import select, update

from app.agents.schemas import DataDesign
from app.db.models import (
    Approval,
    Batch,
    BatchStatus,
    CodeVersion,
    DesignVersion,
    ExecutionReport,
    Job,
    JobStatus,
    PipelineRun,
    Project,
    PublishedVersion,
)
from app.ingest.snapshot import checked_regular_path
from app.jobs.kinds import SCHEDULED_PUBLISH_JOB_KIND
from app.jobs.reports import PASSED_TESTS, ExecutionReportData, build_failure
from app.metabase.builder import build_dashboard
from app.metabase.client import MetabaseClient
from app.publisher.postgres import PublishResult, publish_version, serving_schema_name
from app.services.approvals import approved_parts, assert_publishable, read_verified_tree
from app.services.pipelines import scheduled_dir
from worker.build_preparation import build_workspace
from worker.build_protocol import DATABASE_NAME

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.core.config import PublisherSettings
    from app.ingest.storage import Storage

PASSED_NODES = PASSED_TESTS | {"success"}


class PublicationRefusedError(RuntimeError):
    """The version, its approval or its test evidence does not allow publication."""


async def _run_database(
    session: AsyncSession, storage: Storage, job: Job
) -> tuple[Path, uuid.UUID]:
    """The database of the exact sandbox build the approval names, if all its tests passed."""
    run = await session.get_one(PipelineRun, job.run_id)
    approval = await session.get_one(Approval, uuid.UUID(job.payload["approval_id"]))
    parts, _ = approved_parts(approval)
    build = await session.get_one(Job, uuid.UUID(parts.execution_job_id))
    report = await session.scalar(select(ExecutionReport).where(ExecutionReport.job_id == build.id))
    if approval.run_id != run.id or build.run_id != run.id or report is None:
        raise PublicationRefusedError("The approval does not belong to this run")
    if build.status is not JobStatus.SUCCEEDED or build_failure(
        ExecutionReportData.model_validate(report.report)
    ):
        raise PublicationRefusedError("The approved build did not pass every test")
    return build_workspace(storage, run, build) / DATABASE_NAME, uuid.UUID(parts.batch_id)


async def _scheduled_database(
    session: AsyncSession, storage: Storage, job: Job, project_id: uuid.UUID
) -> tuple[Path, uuid.UUID]:
    """The database Airflow built for a new batch, if every approved test passed on it."""
    batch = await session.get(Batch, uuid.UUID(job.payload["batch_id"]))
    if batch is None or batch.project_id != project_id or batch.status is not BatchStatus.READY:
        raise PublicationRefusedError("The scheduled batch is not a READY batch of this project")
    workspace = scheduled_dir(storage, project_id, batch.id)
    results = json.loads(
        checked_regular_path(storage, workspace / "target" / "run_results.json").read_bytes()
    )["results"]
    if not results or any(item["status"] not in PASSED_NODES for item in results):
        raise PublicationRefusedError("The scheduled build did not pass every test")
    return workspace / DATABASE_NAME, batch.id


async def publish(
    factory: async_sessionmaker[AsyncSession],
    storage: Storage,
    settings: PublisherSettings,
    job: Job,
) -> dict[str, Any]:
    """Publish one approved version for one batch; repeating the job changes nothing.

    Every condition is checked again here because this process alone can write the
    warehouse: approval, code on disk, tests, then row counts and checksums.
    """
    approval_id = uuid.UUID(job.payload["approval_id"])
    async with factory() as session:
        code = await assert_publishable(session, approval_id)
        approval = await session.get_one(Approval, approval_id)
        project = await session.get_one(Project, approval.project_id)
        stored = await session.get_one(DesignVersion, code.design_version_id)
        if job.kind == SCHEDULED_PUBLISH_JOB_KIND:
            database, batch_id = await _scheduled_database(session, storage, job, project.id)
        else:
            database, batch_id = await _run_database(session, storage, job)
    await asyncio.to_thread(read_verified_tree, code)
    result = await asyncio.to_thread(
        publish_version,
        settings.warehouse_dsn.get_secret_value(),
        project_slug=project.slug,
        publication_id=job.id,
        duckdb_path=checked_regular_path(storage, database),
        tables=sorted(DataDesign.model_validate(stored.content).mart_tables()),
    )
    published_id = await _record(factory, approval, code, batch_id, result)
    return {"published_version_id": str(published_id), **result.model_dump(mode="json")}


async def _record(
    factory: async_sessionmaker[AsyncSession],
    approval: Approval,
    code: CodeVersion,
    batch_id: uuid.UUID,
    result: PublishResult,
) -> uuid.UUID:
    async with factory.begin() as session:
        existing = await session.scalar(
            select(PublishedVersion.id).where(
                PublishedVersion.staging_schema == result.staging_schema
            )
        )
        if existing is not None:
            return existing
        await session.execute(
            update(PublishedVersion)
            .where(PublishedVersion.project_id == approval.project_id)
            .values(is_current=False)
        )
        published = PublishedVersion(
            id=uuid.uuid4(),
            project_id=approval.project_id,
            code_version_id=code.id,
            approval_id=approval.id,
            batch_id=batch_id,
            staging_schema=result.staging_schema,
            is_current=True,
            reconciliation=result.model_dump(mode="json"),
        )
        session.add(published)
        return published.id


def warehouse_details(settings: PublisherSettings) -> dict[str, Any]:
    """Connection Metabase uses: same warehouse, but the read-only account."""
    parts = conninfo_to_dict(settings.warehouse_dsn.get_secret_value())
    return {
        "host": parts["host"],
        "port": int(parts.get("port") or 5432),
        "dbname": parts["dbname"],
        "user": settings.metabase_reader_user,
        "password": settings.metabase_reader_password.get_secret_value(),
    }


async def sync_dashboard(
    factory: async_sessionmaker[AsyncSession],
    storage: Storage,
    settings: PublisherSettings,
    job: Job,
) -> dict[str, Any]:
    """Provision the dashboard of a published version without touching the data."""
    del storage
    async with factory() as session:
        published = await session.get_one(
            PublishedVersion, uuid.UUID(job.payload["published_version_id"])
        )
        project = await session.get_one(Project, published.project_id)
        code = await session.get_one(CodeVersion, published.code_version_id)
        stored = await session.get_one(DesignVersion, code.design_version_id)
        approval = await session.get_one(Approval, published.approval_id)
        parts, _ = approved_parts(approval)
        report = await session.scalar(
            select(ExecutionReport).where(
                ExecutionReport.job_id == uuid.UUID(parts.execution_job_id)
            )
        )
    if report is None:
        raise PublicationRefusedError("The published version has no execution report")
    async with MetabaseClient(
        settings.metabase_url,
        settings.metabase_user,
        settings.metabase_password.get_secret_value(),
        public_url=settings.metabase_public_url,
    ) as client:
        await client.login()
        database_id = settings.metabase_database_id or await client.ensure_database(
            settings.metabase_database_name, warehouse_details(settings)
        )
        url = await build_dashboard(
            factory,
            client,
            project_id=project.id,
            project_name=project.name,
            design=DataDesign.model_validate(stored.content),
            catalog=ExecutionReportData.model_validate(report.report).catalog,
            database_id=database_id,
            serving_schema=serving_schema_name(project.slug),
        )
    return {"dashboard_url": url}

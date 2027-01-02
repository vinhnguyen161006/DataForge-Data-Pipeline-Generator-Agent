"""Collect the approved version of a run for the ZIP and the pull request."""

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.schemas import DataDesign
from app.db.models import CodeVersion, DesignVersion, ExecutionReport, Project, RewriteAttempt
from app.export.bundle import ExportManifest, build_export_files, dashboard_config
from app.ingest.storage import Storage
from app.jobs.reports import ExecutionReportData, without_data_values
from app.services.approvals import (
    ApprovalNotAllowedError,
    approved_parts,
    assert_publishable,
    latest_code_approval,
    read_verified_tree,
)


@dataclass(frozen=True)
class Export:
    slug: str
    project_name: str
    version: int
    fingerprint: str
    files: dict[str, bytes]

    @property
    def name(self) -> str:
        return f"{self.slug}-v{self.version}"


def shareable_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    """Keep the verdicts and counts of a rewrite but no rows: a package may become public."""
    shared = dict(evidence)
    if shared.get("run_error"):
        shared["run_error"] = without_data_values(shared["run_error"])
    if shared.get("equivalence"):
        shared["equivalence"] = {
            key: value
            for key, value in shared["equivalence"].items()
            if not key.startswith("sample_")
        }
    return shared


async def approved_export(session: AsyncSession, storage: Storage, run_id: uuid.UUID) -> Export:
    """Build the package of the latest approved version, never of unapproved edits."""
    approval = await latest_code_approval(session, run_id)
    if approval is None:
        raise ApprovalNotAllowedError("The run has no approved version to export")
    code: CodeVersion = await assert_publishable(session, approval.id)
    parts, _ = approved_parts(approval)
    project = await session.get_one(Project, approval.project_id)
    stored = await session.get_one(DesignVersion, code.design_version_id)
    design = DataDesign.model_validate(stored.content)
    execution = (
        await session.scalars(
            select(ExecutionReport).where(
                ExecutionReport.job_id == uuid.UUID(parts.execution_job_id)
            )
        )
    ).one()
    report = ExecutionReportData.model_validate(execution.report)
    rewrites = await session.scalars(
        select(RewriteAttempt)
        .where(RewriteAttempt.run_id == run_id)
        .order_by(RewriteAttempt.created_at, RewriteAttempt.id)
    )
    verification = {
        "approval": {
            "fingerprint": approval.fingerprint,
            "parts": parts.model_dump(mode="json"),
            "independent_review": approval.independent_review,
            "approved_at": approval.created_at.isoformat(),
        },
        "execution": report.model_dump(mode="json"),
        "rewrites": [
            {
                "model": item.model_name,
                "decision": item.decision,
                "evidence": shareable_evidence(item.evidence),
            }
            for item in rewrites
        ],
    }
    manifest_path = storage.manifest_path(project.id, uuid.UUID(parts.batch_id))
    files = build_export_files(
        await asyncio.to_thread(read_verified_tree, code),
        manifest=ExportManifest(
            project_slug=project.slug,
            code_version_id=str(code.id),
            version=code.version,
            approval_fingerprint=approval.fingerprint,
            code_hash=code.code_hash,
            tests_hash=code.tests_hash,
        ),
        dashboard=dashboard_config(project.name, project.slug, design, report.catalog),
        source_manifest=json.loads(await asyncio.to_thread(manifest_path.read_bytes)),
        verification_report=verification,
    )
    return Export(project.slug, project.name, code.version, approval.fingerprint, files)

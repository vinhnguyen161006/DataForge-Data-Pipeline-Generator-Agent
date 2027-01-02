import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.codegen.project import project_hashes
from app.db.models import (
    Approval,
    ApprovalDecision,
    CodeVersion,
    DesignVersion,
    ExecutionReport,
    Gate,
    PipelineRun,
    Project,
    ProjectMember,
    ProjectRole,
    ReviewMode,
)
from app.versioning import VersionParts, assert_approval_matches, read_tree

CODE_VERSION_PART = "code_version_id"


class ApprovalNotAllowedError(Exception):
    """The user may not decide on this version (FR-13, FR-20)."""


async def version_parts(
    session: AsyncSession, code_version_id: uuid.UUID, execution_job_id: uuid.UUID
) -> VersionParts:
    """Collect everything a gate-2 decision binds to for one built code version."""
    row = (
        await session.execute(
            select(CodeVersion, DesignVersion.content_hash, ExecutionReport)
            .join(DesignVersion, DesignVersion.id == CodeVersion.design_version_id)
            .join(ExecutionReport, ExecutionReport.code_version_id == CodeVersion.id)
            .where(CodeVersion.id == code_version_id, ExecutionReport.job_id == execution_job_id)
        )
    ).one_or_none()
    if row is None:
        raise LookupError("The code version has no execution report for this job")
    code, design_hash, report = row
    return VersionParts(
        design_hash=design_hash,
        code_hash=code.code_hash,
        tests_hash=code.tests_hash,
        batch_id=str(report.batch_id),
        execution_job_id=str(execution_job_id),
        report_hash=report.report_hash,
    )


async def review_independence(
    session: AsyncSession, project_id: uuid.UUID, run_id: uuid.UUID, approver_id: uuid.UUID
) -> bool:
    """Require the Reviewer role and return whether the review is independent.

    In team mode the Reviewer must not also be an Engineer, nor have decided on the
    design of this run as an Engineer before their role changed. In solo mode one person
    does both, and the approval records that no independent review took place.
    """
    project = await session.get(Project, project_id)
    roles = set(
        await session.scalars(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project_id, ProjectMember.user_id == approver_id
            )
        )
    )
    if project is None or ProjectRole.REVIEWER not in roles:
        raise ApprovalNotAllowedError("Only a project Reviewer can decide on code")
    independent = ProjectRole.ENGINEER not in roles
    if project.review_mode is ReviewMode.TEAM and not independent:
        raise ApprovalNotAllowedError("In team mode the Reviewer must differ from the Engineer")
    if project.review_mode is ReviewMode.TEAM and await session.scalar(
        select(Approval.id)
        .where(
            Approval.run_id == run_id,
            Approval.gate == Gate.DESIGN,
            Approval.approver_id == approver_id,
        )
        .limit(1)
    ):
        raise ApprovalNotAllowedError("You decided on the design of this run as an Engineer")
    return independent and project.review_mode is ReviewMode.TEAM


async def record_approval(
    session: AsyncSession,
    *,
    run_id: uuid.UUID,
    parts: VersionParts,
    code_version_id: uuid.UUID,
    approver_id: uuid.UUID,
    decision: ApprovalDecision,
    comment: str | None,
) -> Approval:
    """Record one gate-2 decision per presented version, repeating safely after a crash."""
    run = await session.get(PipelineRun, run_id)
    if run is None:
        raise LookupError(f"Run {run_id} does not exist")
    independent = await review_independence(session, run.project_id, run_id, approver_id)
    existing = await session.scalar(
        select(Approval).where(
            Approval.run_id == run_id,
            Approval.gate == Gate.CODE,
            Approval.fingerprint == parts.fingerprint(),
        )
    )
    if existing is not None:
        if (existing.decision, existing.approver_id) != (decision, approver_id):
            raise ValueError("A different decision was already recorded for this version")
        return existing
    approval = Approval(
        project_id=run.project_id,
        run_id=run_id,
        gate=Gate.CODE,
        fingerprint=parts.fingerprint(),
        fingerprint_parts={**parts.model_dump(), CODE_VERSION_PART: str(code_version_id)},
        decision=decision,
        approver_id=approver_id,
        independent_review=independent,
        comment=comment,
    )
    session.add(approval)
    await session.flush()
    return approval


def approved_parts(approval: Approval) -> tuple[VersionParts, uuid.UUID]:
    stored = dict(approval.fingerprint_parts)
    code_version_id = uuid.UUID(stored.pop(CODE_VERSION_PART))
    return VersionParts.model_validate(stored), code_version_id


async def assert_publishable(session: AsyncSession, approval_id: uuid.UUID) -> CodeVersion:
    """Return the approved code version, or raise when the approval does not cover it."""
    approval = await session.get(Approval, approval_id)
    if (
        approval is None
        or approval.gate is not Gate.CODE
        or approval.decision is not ApprovalDecision.APPROVED
    ):
        raise ApprovalNotAllowedError("Publishing requires a gate-2 approval")
    parts, code_version_id = approved_parts(approval)
    current = await version_parts(session, code_version_id, uuid.UUID(parts.execution_job_id))
    assert_approval_matches(parts, current)
    code = await session.get(CodeVersion, code_version_id)
    if code is None:
        raise LookupError(f"Code version {code_version_id} does not exist")
    return code


def read_verified_tree(code: CodeVersion) -> dict[str, bytes]:
    """Read the files of a version, refusing a tree that changed after it was stored."""
    files = read_tree(Path(code.storage_path))
    if project_hashes(files) != (code.code_hash, code.tests_hash):
        raise ApprovalNotAllowedError("The code on disk no longer matches the approved version")
    return files


async def latest_code_approval(session: AsyncSession, run_id: uuid.UUID) -> Approval | None:
    """The approval that currently lets a run be exported: its latest approved version."""
    return await session.scalar(
        select(Approval)
        .where(
            Approval.run_id == run_id,
            Approval.gate == Gate.CODE,
            Approval.decision == ApprovalDecision.APPROVED,
        )
        .order_by(Approval.created_at.desc(), Approval.id.desc())
        .limit(1)
    )

"""Read models of gate 2: files with their diff base, evidence and dashboard queries."""

import asyncio
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.schemas import DataDesign
from app.api.schemas import CodeFileOut, CodeOut, EvidenceOut, RewriteOut
from app.codegen.guard import ALLOWED_PATH
from app.db.models import CodeVersion, DesignVersion, RewriteAttempt
from app.graph.nodes import build_failure
from app.jobs.reports import ExecutionReportData
from app.metabase.cards import CardError, CardQuery, Catalog, card_query
from app.services.approvals import version_parts
from app.versioning import read_tree


def _text_tree(root: str) -> dict[str, str]:
    files = read_tree(Path(root))
    return {path: content.decode("utf-8") for path, content in files.items()}


async def code_view(session: AsyncSession, code_version_id: uuid.UUID) -> CodeOut:
    """Return the version under review next to the version it replaced in the same run."""
    code = await session.get_one(CodeVersion, code_version_id)
    previous = await session.scalar(
        select(CodeVersion)
        .where(CodeVersion.run_id == code.run_id, CodeVersion.version < code.version)
        .order_by(CodeVersion.version.desc())
        .limit(1)
    )
    files = await asyncio.to_thread(_text_tree, code.storage_path)
    before = await asyncio.to_thread(_text_tree, previous.storage_path) if previous else {}
    return CodeOut(
        code_version_id=code.id,
        version=code.version,
        origin=code.origin,
        previous_version=previous.version if previous else None,
        files=[
            CodeFileOut(
                path=path,
                content=files.get(path),
                previous=before.get(path),
                editable=path in files and ALLOWED_PATH.fullmatch(path) is not None,
            )
            for path in sorted({*files, *before})
        ],
    )


def dashboard_queries(design: DataDesign, catalog: Catalog) -> list[CardQuery]:
    marts = {name: columns for name, columns in catalog.items() if name in design.mart_tables()}
    queries = []
    for card in design.dashboard.cards:
        try:
            queries.append(
                card_query(
                    design, card, marts, schema="mart", dialect="postgres", with_filters=True
                )
            )
        except CardError:
            continue
    return queries


async def evidence_view(session: AsyncSession, state: dict[str, Any]) -> EvidenceOut:
    """Collect tests, metrics, rewrites and dashboard configuration of the current version."""
    code = await session.get_one(CodeVersion, uuid.UUID(state["code_version_id"]))
    stored = await session.get_one(DesignVersion, code.design_version_id)
    design = DataDesign.model_validate(stored.content)
    report = ExecutionReportData.model_validate(state["execution_report"])
    baseline = state.get("baseline_report")
    parts = await version_parts(session, code.id, uuid.UUID(state["execution_job_id"]))
    rewrites = await session.scalars(
        select(RewriteAttempt)
        .where(RewriteAttempt.run_id == code.run_id)
        .order_by(RewriteAttempt.created_at, RewriteAttempt.id)
    )
    return EvidenceOut(
        code_version_id=code.id,
        version=code.version,
        origin=code.origin,
        fingerprint=parts.fingerprint(),
        parts=parts,
        passed=build_failure(report) is None,
        report=report,
        baseline=ExecutionReportData.model_validate(baseline) if baseline else None,
        rewrites=[
            RewriteOut(
                model_name=item.model_name,
                decision=item.decision,
                original_sql=item.original_sql,
                candidate_sql=item.candidate_sql,
                evidence=item.evidence,
            )
            for item in rewrites
        ],
        dashboard=dashboard_queries(design, report.catalog),
        dashboard_url=state.get("dashboard_url"),
    )

"""Gate 2, publication and dashboard (FR-13 to FR-15)."""

import uuid
from typing import Any, Literal

from langgraph.runtime import Runtime
from langgraph.types import interrupt

from app.agents.schemas import DataDesign, GeneratedFile
from app.db.models import ApprovalDecision, CodeOrigin, CodeVersion, JobQueue, JobStatus
from app.graph.context import GraphContext
from app.graph.interrupts import CodeGateReply, CodeGateRequest
from app.graph.jobs import consumed, enqueue_job, wait_for_job
from app.graph.nodes import build_failure, store_code_version
from app.graph.state import PipelineState
from app.jobs.reports import ExecutionReportData
from app.services import approvals

PUBLISH_JOB_KIND = "publish"
DASHBOARD_JOB_KIND = "metabase_sync"


async def edited_code(
    runtime_context: GraphContext, state: PipelineState, edits: list[GeneratedFile]
) -> dict[str, Any]:
    """Store user edits as a new code version, which no earlier approval covers."""
    files = {**state["code_files"], **{edit.path: edit.content for edit in edits}}
    generated = [GeneratedFile(path=path, content=content) for path, content in files.items()]
    violations = runtime_context.check_generated_files(generated)
    if violations:
        raise ValueError("; ".join(violations))
    code_version_id = await store_code_version(
        Runtime(context=runtime_context),
        state,
        DataDesign.model_validate(state["design"]),
        generated,
        CodeOrigin.USER_EDIT,
    )
    return {
        "code_version_id": str(code_version_id),
        "code_files": files,
        "code_origin": CodeOrigin.USER_EDIT.value,
        "code_decision": "edit",
        "code_approval_id": None,
        "baseline_report": None,
        "failure_report": None,
        "error": None,
        "failed_step": None,
    }


async def code_gate_node(state: PipelineState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    """Gate 2 (FR-13): the Reviewer decides on one exact, fully tested version."""
    code_version_id = uuid.UUID(state["code_version_id"])
    job_id = uuid.UUID(state["execution_job_id"])
    async with runtime.context.sessionmaker() as session:
        code = await session.get(CodeVersion, code_version_id)
        if code is None:
            raise LookupError(f"Code version {code_version_id} does not exist")
        parts = await approvals.version_parts(session, code_version_id, job_id)
    report = ExecutionReportData.model_validate(state["execution_report"])
    request = CodeGateRequest(
        code_version_id=code_version_id,
        version=code.version,
        origin=code.origin,
        fingerprint=parts.fingerprint(),
        passed=build_failure(report) is None,
    )
    reply = CodeGateReply.model_validate(interrupt(request.model_dump(mode="json")))
    if reply.decision == "edit":
        return await edited_code(runtime.context, state, reply.files)
    if reply.fingerprint != request.fingerprint:
        raise ValueError("The decision was made on another version")
    approved = reply.decision == "approve"
    if approved and not request.passed:
        raise ValueError("A version with failing checks cannot be approved")
    async with runtime.context.sessionmaker.begin() as session:
        approval = await approvals.record_approval(
            session,
            run_id=uuid.UUID(state["run_id"]),
            parts=parts,
            code_version_id=code_version_id,
            approver_id=reply.user_id,
            decision=ApprovalDecision.APPROVED if approved else ApprovalDecision.RETURNED,
            comment=reply.comment,
        )
        approval_id = approval.id
    if not approved:
        return {
            "code_decision": "return",
            "code_approval_id": None,
            "code_feedback": reply.comment,
            "failure_report": None,
            "fix_attempts": 0,
        }
    return {"code_decision": "approve", "code_approval_id": str(approval_id)}


async def publish_node(state: PipelineState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    """Hand the approved version to the publisher, the only process that writes the warehouse."""
    approval_id = uuid.UUID(state["code_approval_id"] or "")
    async with runtime.context.sessionmaker() as session:
        code = await approvals.assert_publishable(session, approval_id)
    job_id = await enqueue_job(
        runtime,
        state,
        kind=PUBLISH_JOB_KIND,
        key=f"{PUBLISH_JOB_KIND}:{approval_id}:{state.get('publish_attempt', 0)}",
        payload={"approval_id": str(approval_id), "build_job_id": state["execution_job_id"]},
        job_queue=JobQueue.PUBLISHER,
        serial_key=f"{PUBLISH_JOB_KIND}:{state['project_id']}",
    )
    outcome = wait_for_job(job_id, PUBLISH_JOB_KIND)
    update: dict[str, Any] = {"consumed_job_ids": consumed(state, job_id)}
    if outcome.status is JobStatus.FAILED or outcome.result is None:
        return {
            **update,
            "error": f"Publishing failed: {outcome.error or 'unknown error'}",
            "failed_step": "publish",
        }
    await runtime.context.register_pipeline(uuid.UUID(state["project_id"]), code)
    return {**update, "published_version_id": outcome.result["published_version_id"]}


async def dashboard_node(state: PipelineState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    """Rebuild the Metabase dashboard; a retry never reloads the mart."""
    published = state["published_version_id"]
    job_id = await enqueue_job(
        runtime,
        state,
        kind=DASHBOARD_JOB_KIND,
        key=f"{DASHBOARD_JOB_KIND}:{published}:{state.get('dashboard_attempt', 0)}",
        payload={"published_version_id": published},
        job_queue=JobQueue.PUBLISHER,
        serial_key=f"{PUBLISH_JOB_KIND}:{state['project_id']}",
    )
    outcome = wait_for_job(job_id, DASHBOARD_JOB_KIND)
    update: dict[str, Any] = {"consumed_job_ids": consumed(state, job_id)}
    if outcome.status is JobStatus.FAILED or outcome.result is None:
        return {
            **update,
            "error": f"Dashboard sync failed: {outcome.error or 'unknown error'}",
            "failed_step": "dashboard",
        }
    return {**update, "dashboard_url": outcome.result["dashboard_url"]}


def route_after_code_gate(state: PipelineState) -> Literal["publish", "codegen", "execute"]:
    """Publish only an approval; an edit is rebuilt and retested; a return goes to Codegen."""
    match state.get("code_decision"):
        case "approve":
            return "publish"
        case "edit":
            return "execute"
        case _:
            return "codegen"


def route_after_publish(state: PipelineState) -> Literal["dashboard", "__end__"]:
    return "__end__" if state.get("error") else "dashboard"

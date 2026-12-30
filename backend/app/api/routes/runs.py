import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import select

from app.agents.schemas import GeneratedFile
from app.api.deps import SessionDep, require_project_member, require_role
from app.api.run_views import run_out
from app.api.schemas import (
    ClarificationAnswers,
    CodeDecision,
    CodeOut,
    DesignDecision,
    EvidenceOut,
    FileEdit,
    RunBuildsOut,
    RunCreate,
    RunOut,
)
from app.core.config import get_api_settings
from app.db.models import Batch, PipelineRun, ProjectRole, RunStatus, User
from app.graph.interrupts import (
    ClarificationAnswer,
    ClarificationReply,
    CodeGateReply,
    DesignGateReply,
    HumanReply,
)
from app.graph.release_nodes import edited_code
from app.graph.state import PipelineState
from app.ingest.storage import Storage
from app.services import batches as batch_service
from app.services import builds as build_service
from app.services import code_review
from app.services import runs as run_service
from app.services.run_lock import RunBusyError

router = APIRouter(prefix="/projects/{project_id}/runs", tags=["runs"])

EngineerDep = Annotated[User, Depends(require_role(ProjectRole.ENGINEER))]
ReviewerDep = Annotated[User, Depends(require_role(ProjectRole.REVIEWER))]
ProjectMemberDep = Annotated[User, Depends(require_project_member)]


@router.post("", response_model=RunOut)
async def create_run(
    project_id: uuid.UUID,
    body: RunCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    _engineer: EngineerDep,
    session: SessionDep,
) -> RunOut:
    """Commit a run for a verified snapshot before scheduling graph execution."""
    storage = Storage(get_api_settings().storage_root)
    try:
        await batch_service.assert_batch_ready(
            session, storage, project_id=project_id, batch_id=body.batch_id
        )
        factory = request.app.state.sessionmaker
        graph = request.app.state.graph
        context = request.app.state.graph_context
        run_id = await run_service.start_run(
            session,
            project_id=project_id,
            batch_id=body.batch_id,
            request_text=body.request_text,
        )
        run = await _get_project_run(session, project_id, run_id)
        response = run_out(run)

    except batch_service.BatchError as exc:
        await session.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except Exception:
        await session.rollback()
        raise
    background_tasks.add_task(run_service.drive_run, factory, graph, context, run_id)
    return response


@router.get("/{run_id}", response_model=RunOut)
async def get_run(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    _member: ProjectMemberDep,
    session: SessionDep,
) -> RunOut:
    """Read persisted run status without advancing the workflow."""
    run = await _get_project_run(session, project_id, run_id)
    return run_out(run)


@router.get("/{run_id}/builds", response_model=RunBuildsOut)
async def get_builds(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    _member: ProjectMemberDep,
    session: SessionDep,
) -> RunBuildsOut:
    """Every generated code version with its sandbox metrics and test results (FR-11)."""
    await _get_project_run(session, project_id, run_id)
    return RunBuildsOut(attempts=await build_service.build_attempts(session, run_id))


@router.post("/{run_id}/clarifications", response_model=RunOut)
async def answer_clarifications(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    body: ClarificationAnswers,
    engineer: EngineerDep,
    session: SessionDep,
    request: Request,
    background_tasks: BackgroundTasks,
) -> RunOut:
    """Accept answers to the current questions and durably schedule their delivery."""
    await _get_project_run(session, project_id, run_id)
    reply = ClarificationReply(
        user_id=engineer.id,
        answers=[
            ClarificationAnswer(question=item.question, answer=item.answer) for item in body.answers
        ],
    )
    return await _accept_human_reply(
        request, background_tasks, project_id, run_id, body.interrupt_id, reply
    )


@router.post("/{run_id}/design-decision", response_model=RunOut)
async def decide_design(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    body: DesignDecision,
    engineer: EngineerDep,
    session: SessionDep,
    request: Request,
    background_tasks: BackgroundTasks,
) -> RunOut:
    """Accept one Engineer decision for the exact design currently under review."""
    await _get_project_run(session, project_id, run_id)
    reply = DesignGateReply(
        user_id=engineer.id,
        decision=body.decision,
        edited_design=body.edited_design,
        comment=body.comment,
    )
    return await _accept_human_reply(
        request,
        background_tasks,
        project_id,
        run_id,
        body.interrupt_id,
        reply,
        body.design_version_id,
    )


async def _accept_human_reply(
    request: Request,
    background_tasks: BackgroundTasks,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    interrupt_id: str,
    reply: HumanReply,
    design_version_id: uuid.UUID | None = None,
) -> RunOut:
    factory = request.app.state.sessionmaker
    graph = request.app.state.graph
    context = request.app.state.graph_context
    try:
        run = await run_service.resume_run(
            factory,
            graph,
            context,
            run_id,
            project_id=project_id,
            interrupt_id=interrupt_id,
            reply=reply,
            design_version_id=design_version_id,
        )
    except run_service.RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Run not found in this project") from exc
    except (
        RunBusyError,
        run_service.RunDecisionConflictError,
        run_service.RunStateConflictError,
    ) as exc:
        raise HTTPException(
            status_code=409, detail="The run has changed or is busy; refresh its status"
        ) from exc
    except run_service.RunDecisionForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except run_service.RunReplyValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    response = run_out(run)
    background_tasks.add_task(run_service.deliver_resume_intents, factory, graph, context, run_id)
    return response


async def _current_state(request: Request, run_id: uuid.UUID) -> dict[str, Any]:
    """Read which version is current from the checkpoint, the owner of that fact."""
    snapshot = await request.app.state.graph.aget_state(run_service.thread_config(run_id))
    values: dict[str, Any] = snapshot.values
    if "code_version_id" not in values:
        raise HTTPException(status_code=404, detail="The run has no code version yet")
    return values


@router.get("/{run_id}/code", response_model=CodeOut)
async def get_code(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    _member: ProjectMemberDep,
    session: SessionDep,
    request: Request,
) -> CodeOut:
    """Files of the current code version next to the previous version."""
    await _get_project_run(session, project_id, run_id)
    state = await _current_state(request, run_id)
    return await code_review.code_view(session, uuid.UUID(state["code_version_id"]))


@router.get("/{run_id}/evidence", response_model=EvidenceOut)
async def get_evidence(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    _member: ProjectMemberDep,
    session: SessionDep,
    request: Request,
) -> EvidenceOut:
    """Test results, performance, rewrite log, dashboard queries and the fingerprint."""
    run = await _get_project_run(session, project_id, run_id)
    if run.status not in {
        RunStatus.WAITING_CODE_APPROVAL,
        RunStatus.PUBLISHED,
        RunStatus.FAILED,
    }:
        raise HTTPException(status_code=409, detail="The current version is still being built")
    state = await _current_state(request, run_id)
    try:
        return await code_review.evidence_view(session, state)
    except (KeyError, LookupError) as exc:
        raise HTTPException(status_code=404, detail="The version has no evidence") from exc


@router.put("/{run_id}/code", response_model=RunOut)
async def edit_code(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    body: Annotated[list[FileEdit], Field(min_length=1)],
    engineer: EngineerDep,
    session: SessionDep,
    request: Request,
    background_tasks: BackgroundTasks,
) -> RunOut:
    """Store edits as a new version that is rebuilt, tested and reviewed again.

    Works at gate 2 and after publication; the published version keeps serving.
    """
    run = await _get_project_run(session, project_id, run_id)
    files = [GeneratedFile(path=item.path, content=item.content) for item in body]
    if run.status is RunStatus.WAITING_CODE_APPROVAL and run.interrupt_id is not None:
        reply = CodeGateReply(user_id=engineer.id, decision="edit", files=files)
        return await _accept_human_reply(
            request, background_tasks, project_id, run_id, run.interrupt_id, reply
        )
    if run.status is not RunStatus.PUBLISHED:
        raise HTTPException(status_code=409, detail="The code cannot be edited at this step")
    context = request.app.state.graph_context
    problems = context.check_generated_files(files)
    if problems:
        raise HTTPException(status_code=422, detail="; ".join(problems))

    async def change(state: PipelineState) -> dict[str, Any]:
        return await edited_code(context, state, files)

    return await _reopen(request, background_tasks, run_id, "code_gate", change)


@router.post("/{run_id}/code-decision", response_model=RunOut)
async def decide_code(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    body: CodeDecision,
    reviewer: ReviewerDep,
    session: SessionDep,
    request: Request,
    background_tasks: BackgroundTasks,
) -> RunOut:
    """Gate 2: only a Reviewer decides, and only on the version whose evidence they saw."""
    run = await _get_project_run(session, project_id, run_id)
    if run.status is not RunStatus.WAITING_CODE_APPROVAL or run.interrupt_id is None:
        raise HTTPException(status_code=409, detail="The run is not waiting for a code review")
    reply = CodeGateReply(
        user_id=reviewer.id,
        decision=body.decision,
        fingerprint=body.fingerprint,
        comment=body.comment,
    )
    return await _accept_human_reply(
        request, background_tasks, project_id, run_id, run.interrupt_id, reply
    )


@router.post("/{run_id}/publish/retry", response_model=RunOut)
async def retry_publish(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    _engineer: EngineerDep,
    session: SessionDep,
    request: Request,
    background_tasks: BackgroundTasks,
) -> RunOut:
    """Publish the approved version again after a failed attempt."""
    run = await _get_project_run(session, project_id, run_id)
    if run.status is not RunStatus.FAILED or run.current_step != "publish":
        raise HTTPException(status_code=409, detail="The run has no failed publication")

    async def change(state: PipelineState) -> dict[str, Any]:
        return {
            "publish_attempt": state.get("publish_attempt", 0) + 1,
            "error": None,
            "failed_step": None,
        }

    return await _reopen(request, background_tasks, run_id, "code_gate", change)


@router.post("/{run_id}/dashboard/retry", response_model=RunOut)
async def retry_dashboard(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    _engineer: EngineerDep,
    session: SessionDep,
    request: Request,
    background_tasks: BackgroundTasks,
) -> RunOut:
    """Run only the Metabase step again; stored ids keep it from creating duplicates."""
    await _get_project_run(session, project_id, run_id)
    state = await _current_state(request, run_id)
    if "published_version_id" not in state or state.get("failed_step") not in {None, "dashboard"}:
        raise HTTPException(status_code=409, detail="The run has no published version")

    async def change(state: PipelineState) -> dict[str, Any]:
        return {
            "dashboard_attempt": state.get("dashboard_attempt", 0) + 1,
            "error": None,
            "failed_step": None,
        }

    return await _reopen(request, background_tasks, run_id, "publish", change)


async def _reopen(
    request: Request,
    background_tasks: BackgroundTasks,
    run_id: uuid.UUID,
    as_node: str,
    change: Callable[[PipelineState], Awaitable[dict[str, Any]]],
) -> RunOut:
    state = request.app.state
    try:
        run = await run_service.reopen_run(
            state.sessionmaker, state.graph, run_id, as_node=as_node, change=change
        )
    except (RunBusyError, run_service.RunDecisionConflictError) as exc:
        raise HTTPException(
            status_code=409, detail="The run has changed or is busy; refresh its status"
        ) from exc
    background_tasks.add_task(
        run_service.drive_run, state.sessionmaker, state.graph, state.graph_context, run_id
    )
    return run_out(run)


async def _get_project_batch(
    session: SessionDep,
    project_id: uuid.UUID,
    batch_id: uuid.UUID,
) -> Batch:
    batch = await session.scalar(
        select(Batch).where(
            Batch.id == batch_id,
            Batch.project_id == project_id,
        )
    )

    if batch is None:
        raise HTTPException(
            status_code=404,
            detail="Batch not found in this project",
        )

    return batch


async def _get_project_run(
    session: SessionDep,
    project_id: uuid.UUID,
    run_id: uuid.UUID,
) -> PipelineRun:
    run = await session.scalar(
        select(PipelineRun).where(
            PipelineRun.id == run_id,
            PipelineRun.project_id == project_id,
        )
    )

    if run is None:
        raise HTTPException(
            status_code=404,
            detail="Run not found in this project",
        )

    return run

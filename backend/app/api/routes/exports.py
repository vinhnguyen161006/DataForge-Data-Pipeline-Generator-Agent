import uuid
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.deps import SessionDep, require_project_member, require_role
from app.api.schemas import PullRequestCreate, PullRequestOut
from app.core.config import get_api_settings
from app.db.models import PipelineRun, ProjectRole, User
from app.export.bundle import build_zip
from app.export.github_pr import PullRequestError, PullRequestTarget
from app.export.github_pr import open_pull_request as send_pull_request
from app.ingest.storage import Storage
from app.services.approvals import ApprovalNotAllowedError
from app.services.exports import Export, approved_export
from app.versioning import StaleApprovalError

router = APIRouter(prefix="/projects/{project_id}/runs/{run_id}/export", tags=["export"])


async def load_export(project_id: uuid.UUID, run_id: uuid.UUID, session: SessionDep) -> Export:
    run = await session.get(PipelineRun, run_id)
    if run is None or run.project_id != project_id:
        raise HTTPException(status_code=404, detail="Run not found in this project")
    try:
        return await approved_export(session, Storage(get_api_settings().storage_root), run_id)
    except (ApprovalNotAllowedError, StaleApprovalError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/zip")
async def download_zip(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    session: SessionDep,
    _member: Annotated[User, Depends(require_project_member)],
) -> Response:
    """Download the deterministic ZIP of the approved version (FR-18)."""
    export = await load_export(project_id, run_id, session)
    return Response(
        build_zip(export.files),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{export.name}.zip"'},
    )


@router.post("/pull-request", response_model=PullRequestOut)
async def open_pull_request(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    body: PullRequestCreate,
    session: SessionDep,
    _engineer: Annotated[User, Depends(require_role(ProjectRole.ENGINEER))],
) -> PullRequestOut:
    """Open a pull request with the same files as the ZIP; it is never merged here (FR-19)."""
    token = get_api_settings().github_token.get_secret_value()
    if not token:
        raise HTTPException(status_code=503, detail="No GitHub token is configured")
    export = await load_export(project_id, run_id, session)
    target = PullRequestTarget(
        owner=body.owner,
        repo=body.repo,
        base_branch=body.base_branch,
        head_branch=f"dataforge/{export.name}-{export.fingerprint[:8]}",
    )
    text = (
        f"Pipeline version {export.version}, approved with fingerprint `{export.fingerprint}`.\n\n"
        "Start with `README.md`. `verification_report.json` holds the test evidence."
    )
    try:
        url = await send_pull_request(
            token, target, export.files, f"Add {export.project_name} data pipeline", text
        )
    except PullRequestError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except httpx.TransportError as exc:
        raise HTTPException(status_code=503, detail="GitHub is unreachable") from exc
    return PullRequestOut(url=url)

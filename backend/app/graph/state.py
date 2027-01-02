from typing import Any, TypedDict


class PipelineState(TypedDict, total=False):
    run_id: str
    project_id: str
    batch_id: str
    request_text: str

    consumed_job_ids: list[str]
    profile: dict[str, Any]
    questions: list[dict[str, Any]]
    clarification_answers: list[dict[str, str]]
    design_version_id: str
    design: dict[str, Any]
    design_approved: bool
    design_feedback: str | None

    code_version_id: str
    code_files: dict[str, str]
    execution_job_id: str
    execution_report: dict[str, Any]
    failure_report: str | None
    fix_attempts: int

    code_origin: str
    rewrite_tasks: list[dict[str, Any]]
    fallback: dict[str, Any] | None
    baseline_report: dict[str, Any] | None

    code_decision: str
    code_approval_id: str | None
    code_feedback: str | None

    publish_attempt: int
    dashboard_attempt: int
    published_version_id: str
    dashboard_url: str
    error: str | None
    failed_step: str | None

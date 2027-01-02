import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, TypeAdapter, model_validator

from app.agents.schemas import ClarificationQuestion, DataDesign, GeneratedFile
from app.db.models import CodeOrigin, JobStatus, RunStatus


class JobWait(BaseModel):
    """Pending payload while the run waits for a worker job to finish."""

    kind: Literal["job"] = "job"
    job_id: uuid.UUID
    job_kind: str


class ClarificationRequest(BaseModel):
    """Pending payload while the Modeler waits for the Engineer's answers (FR-05)."""

    kind: Literal["clarification"] = "clarification"
    questions: list[ClarificationQuestion] = Field(min_length=1)


class DesignGateRequest(BaseModel):
    """Pending payload at gate 1 (FR-06): the exact design version under review."""

    kind: Literal["design_gate"] = "design_gate"
    design_version_id: uuid.UUID
    version: int
    design: DataDesign
    edited_by_user: bool


class CodeGateRequest(BaseModel):
    """Pending payload at gate 2 (FR-13): the exact version a decision will bind to."""

    kind: Literal["code_gate"] = "code_gate"
    code_version_id: uuid.UUID
    version: int
    origin: CodeOrigin
    fingerprint: str
    passed: bool


HumanRequest = ClarificationRequest | DesignGateRequest | CodeGateRequest
Pending = Annotated[
    JobWait | ClarificationRequest | DesignGateRequest | CodeGateRequest,
    Field(discriminator="kind"),
]
pending_adapter: TypeAdapter[JobWait | HumanRequest] = TypeAdapter(Pending)

WAITING_STATUS: dict[str, RunStatus] = {
    "job": RunStatus.WAITING_JOB,
    "clarification": RunStatus.WAITING_CLARIFICATION,
    "design_gate": RunStatus.WAITING_DESIGN_APPROVAL,
    "code_gate": RunStatus.WAITING_CODE_APPROVAL,
}


class JobOutcome(BaseModel):
    """Resume value for JobWait, delivered once the job reaches a terminal status."""

    job_id: uuid.UUID
    status: Literal[JobStatus.SUCCEEDED, JobStatus.FAILED]
    result: dict[str, Any] | None = None
    error: str | None = None


class ClarificationAnswer(BaseModel):
    question: str = Field(min_length=1)
    answer: str = Field(min_length=1)


class ClarificationReply(BaseModel):
    """Resume value for ClarificationRequest."""

    user_id: uuid.UUID
    answers: list[ClarificationAnswer] = Field(min_length=1)


class DesignGateReply(BaseModel):
    """Resume value for DesignGateRequest.

    Approve may carry an edited design, which becomes a new design version and is
    the one the approval binds to. Return must explain why, so the Modeler can revise.
    """

    user_id: uuid.UUID
    decision: Literal["approve", "return"]
    edited_design: DataDesign | None = None
    comment: str | None = None

    @model_validator(mode="after")
    def check_decision(self) -> "DesignGateReply":
        if self.decision == "return":
            if self.edited_design is not None:
                raise ValueError("a returned design cannot carry edits")
            if not (self.comment and self.comment.strip()):
                raise ValueError("returning a design requires a comment")
        return self


class CodeGateReply(BaseModel):
    """Resume value for CodeGateRequest: a Reviewer decision or an Engineer edit.

    A decision names the fingerprint it was made on. An edit carries files and leads to
    a new version that is rebuilt, tested and reviewed again.
    """

    user_id: uuid.UUID
    decision: Literal["approve", "return", "edit"]
    fingerprint: str | None = None
    comment: str | None = None
    files: list[GeneratedFile] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_decision(self) -> "CodeGateReply":
        if (self.decision == "edit") != bool(self.files):
            raise ValueError("only an edit carries files, and it needs at least one")
        if self.decision != "edit" and not self.fingerprint:
            raise ValueError("a decision requires the reviewed fingerprint")
        if self.decision == "return" and not (self.comment and self.comment.strip()):
            raise ValueError("returning code requires a comment")
        return self


HumanReply = ClarificationReply | DesignGateReply | CodeGateReply
REPLY_TYPES: dict[str, type[HumanReply]] = {
    "clarification": ClarificationReply,
    "design_gate": DesignGateReply,
    "code_gate": CodeGateReply,
}

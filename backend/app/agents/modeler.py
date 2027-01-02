from collections.abc import Callable

from app.agents.llm import StructuredLLM
from app.agents.prompting import ask
from app.agents.schemas import DataDesign, ModelerOutput, validate_modeler_output
from app.profiler.schemas import DataProfile


async def propose_design(
    llm: StructuredLLM,
    *,
    request_text: str,
    profile: DataProfile,
    answers: list[dict[str, str]],
    returned_design: DataDesign | None = None,
    reviewer_feedback: str | None = None,
    check: Callable[[ModelerOutput], list[str]] = validate_modeler_output,
) -> ModelerOutput:
    """Propose a justified design or ask clarification questions.

    Uses the statistical profile rather than complete source rows.
    """
    if not isinstance(profile, DataProfile):
        raise TypeError("profile must be a DataProfile instance.")
    return await ask(
        llm,
        prompt_name="modeler.md",
        task="Use the following input to propose a design or ask clarification questions.",
        context={
            "request_text": request_text,
            "profile": profile.model_dump(mode="json"),
            "answers": answers,
            "returned_design": (
                returned_design.model_dump(mode="json") if returned_design is not None else None
            ),
            "reviewer_feedback": reviewer_feedback,
        },
        schema=ModelerOutput,
        check=check,
    )

from app.agents.llm import StructuredLLM
from app.agents.prompting import ask
from app.agents.schemas import CodegenOutput, DataDesign
from app.profiler.schemas import DataProfile


async def generate_models(
    llm: StructuredLLM,
    *,
    design: DataDesign,
    profile: DataProfile,
    examples: list[str],
    previous_files: dict[str, str] | None = None,
    failure_report: str | None = None,
    reviewer_feedback: str | None = None,
) -> CodegenOutput:
    """Generate or repair silver and mart models from an approved design (FR-07).

    The caller guards and builds the files; a rejection comes back as failure_report.
    """
    if not isinstance(profile, DataProfile):
        raise TypeError("profile must be a DataProfile instance.")
    return await ask(
        llm,
        prompt_name="codegen.md",
        task=(
            "Repair the previous files and return the complete corrected set."
            if previous_files
            else "Write the silver and mart models for the approved design."
        ),
        context={
            "design": design.model_dump(mode="json"),
            "band_expressions": {
                dimension.business_key[0]: dimension.band_expression
                for dimension in design.dimensions
                if dimension.bands
            },
            "profile": profile.model_dump(mode="json"),
            "examples": examples,
            "previous_files": previous_files,
            "failure_report": failure_report,
            "reviewer_feedback": reviewer_feedback,
        },
        schema=CodegenOutput,
    )

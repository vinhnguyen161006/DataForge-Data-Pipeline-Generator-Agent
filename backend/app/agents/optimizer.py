from pydantic import BaseModel

from app.agents.llm import StructuredLLM
from app.agents.prompting import ask
from app.agents.schemas import OptimizerOutput


class ModelPerf(BaseModel):
    model_name: str
    compiled_sql: str
    median_seconds: float
    rows_scanned: int | None = None


async def propose_rewrites(
    llm: StructuredLLM, *, slowest: list[ModelPerf], max_candidates: int
) -> OptimizerOutput:
    """Ask for at most max_candidates rewrites; app.optimizer.judge decides which survive."""
    output = await ask(
        llm,
        prompt_name="optimizer.md",
        task=f"Propose at most {max_candidates} rewrites for these models.",
        context={"models": [model.model_dump(mode="json") for model in slowest]},
        schema=OptimizerOutput,
    )
    known = {model.model_name for model in slowest}
    kept = [proposal for proposal in output.proposals if proposal.model_name in known]
    return OptimizerOutput(proposals=kept[:max_candidates])

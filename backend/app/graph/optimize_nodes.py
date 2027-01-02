"""Optimizer loop (FR-12): propose rewrites, measure them in the sandbox, judge by code."""

import logging
import uuid
from itertools import zip_longest
from typing import Any, Literal

from langgraph.runtime import Runtime
from sqlalchemy import select

from app.agents.optimizer import ModelPerf
from app.agents.schemas import DataDesign, GeneratedFile
from app.codegen.guard import check_sql
from app.codegen.refs import to_model_sql, to_plain_sql
from app.compare.benchmark import is_faster
from app.db.models import CodeOrigin, JobStatus, RewriteAttempt
from app.graph.context import GraphContext
from app.graph.jobs import consumed, enqueue_job, wait_for_job
from app.graph.nodes import store_code_version
from app.graph.state import PipelineState
from app.jobs.kinds import BENCHMARK_JOB_KIND
from app.jobs.reports import (
    MODEL_PASSED,
    ExecutionReportData,
    RewriteBenchmarkData,
    RewriteCandidate,
    RewriteMeasurement,
    RewriteTask,
)
from app.optimizer.judge import CandidateOutcome, Judgement, RewriteDecision, judge, select_best
from app.optimizer.rules import rule_based_candidates

logger = logging.getLogger(__name__)

SLOWEST_MODELS = 3


def _model_paths(state: PipelineState) -> dict[str, str]:
    return {path.rsplit("/", 1)[-1].removesuffix(".sql"): path for path in state["code_files"]}


def slowest_models(state: PipelineState) -> list[ModelPerf]:
    """Rank the generated models by build time; bronze is not rewritten."""
    report = ExecutionReportData.model_validate(state["execution_report"])
    paths = _model_paths(state)
    ranked = sorted(
        (
            metrics
            for metrics in report.models
            if metrics.model_name in paths and metrics.status == MODEL_PASSED
        ),
        key=lambda metrics: metrics.seconds,
        reverse=True,
    )
    return [
        ModelPerf(
            model_name=metrics.model_name,
            compiled_sql=to_plain_sql(state["code_files"][paths[metrics.model_name]]),
            median_seconds=metrics.seconds,
            rows_scanned=metrics.rows_scanned,
        )
        for metrics in ranked[:SLOWEST_MODELS]
    ]


async def _llm_candidates(
    context: GraphContext, slowest: list[ModelPerf]
) -> dict[str, list[RewriteCandidate]]:
    """The LLM only adds proposals, so losing it must not cost the run a valid build."""
    try:
        output = await context.propose_rewrites(slowest, context.budget.max_candidates)
    except Exception:
        logger.exception("the optimizer proposed no rewrites; continuing with rules only")
        return {}
    candidates: dict[str, list[RewriteCandidate]] = {}
    for proposal in output.proposals:
        candidates.setdefault(proposal.model_name, []).append(
            RewriteCandidate(
                source="llm", idea=proposal.idea, sql=to_plain_sql(proposal.candidate_sql)
            )
        )
    return candidates


def _guard_problem(path: str, candidate: RewriteCandidate) -> str | None:
    problems = check_sql(GeneratedFile(path=path, content=to_model_sql(candidate.sql)))
    return "; ".join(problems) or None


async def optimize_node(state: PipelineState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    """Collect rule and LLM candidates for the slowest models within the budget."""
    context = runtime.context
    slowest = slowest_models(state) if context.budget.max_candidates > 0 else []
    if not slowest:
        return {"rewrite_tasks": [], "baseline_report": None}
    proposed = await _llm_candidates(context, slowest)
    catalog = ExecutionReportData.model_validate(state["execution_report"]).catalog
    paths = _model_paths(state)
    remaining = context.budget.max_candidates
    tasks = []
    for model in slowest:
        rules = [
            RewriteCandidate(source="rule", idea=name, sql=sql)
            for name, sql in rule_based_candidates(model.compiled_sql, catalog)
        ]
        mixed = [
            candidate
            for pair in zip_longest(proposed.get(model.model_name, []), rules)
            for candidate in pair
            if candidate is not None and candidate.sql != model.compiled_sql
        ][:remaining]
        remaining -= len(mixed)
        if mixed:
            tasks.append(
                {
                    **RewriteTask(
                        model_name=model.model_name,
                        original_sql=model.compiled_sql,
                        candidates=mixed,
                    ).model_dump(mode="json"),
                    "guard": [_guard_problem(paths[model.model_name], item) for item in mixed],
                }
            )
    return {"rewrite_tasks": tasks, "baseline_report": None}


def _split_guarded(
    raw_tasks: list[dict[str, Any]],
) -> tuple[list[RewriteTask], list[RewriteMeasurement]]:
    """Candidates the guard refuses never reach the sandbox but are still logged."""
    tasks, refused = [], []
    for raw in raw_tasks:
        task = RewriteTask.model_validate({key: raw[key] for key in RewriteTask.model_fields})
        allowed = []
        for candidate, problem in zip(task.candidates, raw["guard"], strict=True):
            if problem is None:
                allowed.append(candidate)
            else:
                refused.append(
                    RewriteMeasurement(
                        model_name=task.model_name,
                        source=candidate.source,
                        idea=candidate.idea,
                        candidate_sql=candidate.sql,
                        run_error=f"Guard rejected the rewrite: {problem}",
                    )
                )
        if allowed:
            tasks.append(task.model_copy(update={"candidates": allowed}))
    return tasks, refused


def judge_measurement(measurement: RewriteMeasurement, min_improvement: float) -> Judgement:
    speed = (
        is_faster(measurement.baseline, measurement.candidate, min_improvement)
        if measurement.baseline is not None and measurement.candidate is not None
        else None
    )
    return judge(
        CandidateOutcome(
            model_name=measurement.model_name,
            candidate_sql=measurement.candidate_sql,
            run_error=measurement.run_error,
            timed_out=measurement.timed_out,
            equivalence=measurement.equivalence,
            speed=speed,
        )
    )


async def _log_attempts(
    runtime: Runtime[GraphContext],
    state: PipelineState,
    originals: dict[str, str],
    judged: list[tuple[RewriteMeasurement, Judgement]],
) -> None:
    """Record every candidate once per code version, kept or rejected, with its evidence."""
    run_id = uuid.UUID(state["run_id"])
    code_version_id = state["code_version_id"]
    async with runtime.context.sessionmaker.begin() as session:
        logged = await session.scalar(
            select(RewriteAttempt.id)
            .where(
                RewriteAttempt.run_id == run_id,
                RewriteAttempt.evidence["code_version_id"].as_string() == code_version_id,
            )
            .limit(1)
        )
        if logged is not None:
            return
        for measurement, judgement in judged:
            evidence = measurement.model_dump(mode="json", exclude={"model_name", "candidate_sql"})
            speed = judgement.outcome.speed
            session.add(
                RewriteAttempt(
                    run_id=run_id,
                    model_name=measurement.model_name,
                    original_sql=originals[measurement.model_name],
                    candidate_sql=measurement.candidate_sql,
                    decision=judgement.decision.value,
                    evidence={
                        **evidence,
                        "speed": speed.model_dump(mode="json") if speed else None,
                        "code_version_id": code_version_id,
                    },
                )
            )


async def benchmark_node(state: PipelineState, runtime: Runtime[GraphContext]) -> dict[str, Any]:
    """Measure candidates on the built database and keep only proven rewrites.

    Kept rewrites become a new code version that must pass the full build again; the
    version it replaces is remembered as the fallback.
    """
    raw_tasks = state.get("rewrite_tasks", [])
    if not raw_tasks:
        return {"code_origin": CodeOrigin.CODEGEN.value}
    budget = runtime.context.budget
    tasks, measurements = _split_guarded(raw_tasks)
    update: dict[str, Any] = {"rewrite_tasks": [], "code_origin": CodeOrigin.CODEGEN.value}
    if tasks:
        job_id = await enqueue_job(
            runtime,
            state,
            kind=BENCHMARK_JOB_KIND,
            key=f"{BENCHMARK_JOB_KIND}:{state['code_version_id']}",
            payload={
                "code_version_id": state["code_version_id"],
                "build_job_id": state["execution_job_id"],
                "tasks": [task.model_dump(mode="json") for task in tasks],
                "repeats": budget.benchmark_repeats,
                "max_seconds": budget.max_seconds,
            },
        )
        outcome = wait_for_job(job_id, BENCHMARK_JOB_KIND)
        update["consumed_job_ids"] = consumed(state, job_id)
        if outcome.status is JobStatus.FAILED:
            logger.warning("rewrite benchmark failed; keeping the original models")
        else:
            measurements += RewriteBenchmarkData.model_validate(outcome.result).measurements

    judged = [
        (item, judge_measurement(item, budget.min_relative_improvement)) for item in measurements
    ]
    originals = {task["model_name"]: task["original_sql"] for task in raw_tasks}
    await _log_attempts(runtime, state, originals, judged)
    if not any(judgement.decision is RewriteDecision.KEPT for _, judgement in judged):
        return update

    files = dict(state["code_files"])
    for name, original in originals.items():
        best = select_best(
            original, [judgement for item, judgement in judged if item.model_name == name]
        )
        if best != original:
            files[_model_paths(state)[name]] = to_model_sql(best)
    code_version_id = await store_code_version(
        runtime,
        state,
        DataDesign.model_validate(state["design"]),
        [GeneratedFile(path=path, content=content) for path, content in files.items()],
        CodeOrigin.OPTIMIZER,
    )
    return {
        **update,
        "fallback": {
            key: state[key]
            for key in ("code_version_id", "code_files", "execution_job_id", "execution_report")
        },
        "baseline_report": state["execution_report"],
        "code_version_id": str(code_version_id),
        "code_files": files,
        "code_origin": CodeOrigin.OPTIMIZER.value,
    }


def route_after_benchmark(state: PipelineState) -> Literal["execute", "code_gate"]:
    """A version with kept rewrites is rebuilt and tested in full before gate 2."""
    return "execute" if state.get("code_origin") == CodeOrigin.OPTIMIZER.value else "code_gate"

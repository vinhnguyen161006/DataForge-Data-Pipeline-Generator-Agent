"""Offline evaluation: run whole pipelines without the web app and score them.

It needs Linux (the sandbox), a PostgreSQL migrated to head in DATAFORGE_APP_DATABASE_URL
and the raw files. `--agents reference` replays the hand-written designs and models, which
checks the harness and gives the human baseline; `--agents gemini` measures the product.
"""

import argparse
import asyncio
import dataclasses
import json
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm import StructuredLLM
from app.agents.schemas import CodegenOutput, DataDesign, ModelerOutput
from app.codegen.project import DagConfig
from app.core.config import ApiSettings, WorkerSettings
from app.db.models import (
    CodeVersion,
    JobQueue,
    PipelineRun,
    Project,
    RewriteAttempt,
    RunStatus,
    User,
)
from app.db.session import make_engine, make_sessionmaker
from app.graph.builder import PipelineGraph, build_graph
from app.graph.context import GraphContext, make_graph_context, no_rewrites
from app.graph.interrupts import ClarificationAnswer, ClarificationReply, DesignGateReply
from app.graph.nodes import build_failure
from app.ingest.manifest import BatchManifest
from app.ingest.storage import Storage
from app.jobs import queue
from app.jobs.reports import ExecutionReportData
from app.retrieval.store import make_example_finder
from app.services import batches
from app.services.runs import (
    deliver_finished_jobs,
    deliver_resume_intents,
    drive_run,
    resume_run,
    start_run,
    thread_config,
)
from fault_injection import copy_batch, inject
from metrics import (
    TaskScore,
    detects_fault,
    passed_test_share,
    rewrite_statistics,
    score_design,
    wrong_answers,
)
from tasks import GOLDEN_ROOT, EvalTask, load_tasks, write_expected
from worker.build_protocol import DATABASE_NAME, SandboxJob
from worker.build_runner import run_dbt_build
from worker.duckdb_runtime import DuckDBLimits
from worker.lifecycle import execute_job
from worker.profile_protocol import ProfileIdentity
from worker.sandbox import Limits

VARIANTS: dict[str, dict[str, bool]] = {
    "full": {},
    "no_retrieval": {"retrieval": False},
    "no_optimizer": {"optimizer": False},
    "no_tests": {"generate_tests": False},
}
FAULT_BUILDS = 2
MAX_UPLOAD_BYTES = 2 * 1024**3
WORKER_ID = "evaluation"
WORKER = WorkerSettings(_env_file=None, worker_id=WORKER_ID, lease_seconds=1200)
Factory = async_sessionmaker[AsyncSession]


@dataclasses.dataclass
class Evaluation:
    task: EvalTask
    agents: str
    raw_dir: Path
    factory: Factory
    settings: ApiSettings
    storage: Storage
    retrieval: bool = True
    optimizer: bool = True
    generate_tests: bool = True

    def __post_init__(self) -> None:
        self.llm = StructuredLLM(
            self.settings.gemini_api_key.get_secret_value(), self.settings.gemini_model
        )
        self.questions = 0
        self.assumptions = 0

    def context(self) -> GraphContext:
        """Wire the agents under test; the measured dataset is never used as an example."""
        settings = self.settings.model_copy(
            update={"retrieval_top_k": self.settings.retrieval_top_k if self.retrieval else 0}
        )
        finder = make_example_finder(settings, [self.task.dataset])
        context = make_graph_context(self.factory, self.llm, settings, finder)
        budget = context.budget.model_copy(update={} if self.optimizer else {"max_candidates": 0})
        if self.agents == "gemini":
            return dataclasses.replace(context, budget=budget)

        async def reference_design(**_: Any) -> ModelerOutput:
            return ModelerOutput(design=self.task.reference_design())

        async def reference_code(**_: Any) -> CodegenOutput:
            return CodegenOutput(files=self.task.reference_models())

        return dataclasses.replace(
            context,
            budget=budget,
            propose_design=reference_design,
            generate_code=reference_code,
            propose_rewrites=no_rewrites,
        )

    async def create_run(self) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
        async with self.factory.begin() as session:
            user = User(
                email=f"eval-{uuid.uuid4().hex}@example.com", password_hash=uuid.uuid4().hex
            )
            session.add(user)
            await session.flush()
            slug = f"eval-{uuid.uuid4().hex[:12]}"
            project = Project(slug=slug, name=self.task.task_id, created_by=user.id)
            session.add(project)
            await session.flush()
            batch = await batches.create_batch(
                session, project_id=project.id, required_files=self.task.files
            )
            target = {"project_id": project.id, "batch_id": batch.id}
            for name in self.task.files:
                with (self.raw_dir / name).open("rb") as stream:
                    stored = await batches.upload_file(
                        session,
                        self.storage,
                        **target,
                        filename=name,
                        stream=stream,
                        max_bytes=MAX_UPLOAD_BYTES,
                    )
                await batches.confirm_read_config(
                    session, self.storage, **target, file_id=stored.id, config=stored.read_config
                )
            await batches.mark_batch_ready(session, self.storage, **target)
        async with self.factory() as session:
            await batches.publish_ready_marker(session, self.storage, **target)
            run_id = await start_run(session, request_text=self.task.request_text, **target)
        return project.id, user.id, run_id

    def decide_design(self, run: PipelineRun, user_id: uuid.UUID) -> DesignGateReply:
        """Stand in for the Engineer: accept the design and settle its open assumptions."""
        design = DataDesign.model_validate((run.pending or {})["design"])
        self.assumptions = len(design.assumptions)
        update: dict[str, Any] = {"assumptions": []}
        if not self.generate_tests:
            update["constraints"] = []
        edited = design.model_copy(update=update)
        return DesignGateReply(
            user_id=user_id,
            decision="approve",
            edited_design=None if edited == design else edited,
        )

    async def drive(self, graph: PipelineGraph, context: GraphContext) -> PipelineRun:
        """Advance one run to gate 2, answering as a person would and working its jobs."""
        project_id, user_id, run_id = await self.create_run()
        await drive_run(self.factory, graph, context, run_id)
        while True:
            async with self.factory() as session:
                run = await session.get_one(PipelineRun, run_id)
            reply: DesignGateReply | ClarificationReply
            if run.status is RunStatus.WAITING_JOB:
                job = await queue.claim_next(
                    self.factory,
                    queue=JobQueue.SANDBOX,
                    worker_id=WORKER_ID,
                    lease_seconds=WORKER.lease_seconds,
                )
                if job is None:
                    raise RuntimeError("The run waits for a job that is not queued")
                await execute_job(self.factory, self.storage, WORKER, job, shutdown=asyncio.Event())
                await deliver_finished_jobs(self.factory, graph, context)
                continue
            if run.status is RunStatus.WAITING_DESIGN_APPROVAL:
                reply = self.decide_design(run, user_id)
            elif run.status is RunStatus.WAITING_CLARIFICATION:
                questions = (run.pending or {})["questions"]
                self.questions += len(questions)
                reply = ClarificationReply(
                    user_id=user_id,
                    answers=[
                        ClarificationAnswer(
                            question=item["question"], answer=self.task.clarification
                        )
                        for item in questions
                    ],
                )
            else:
                return run
            shown = (run.pending or {}).get("design_version_id")
            await resume_run(
                self.factory,
                graph,
                context,
                run_id,
                project_id=project_id,
                interrupt_id=run.interrupt_id or "",
                reply=reply,
                design_version_id=uuid.UUID(shown) if shown else None,
            )
            await deliver_resume_intents(self.factory, graph, context, run_id)

    def build_again(
        self, code: CodeVersion, run: PipelineRun, raw_dir: Path
    ) -> ExecutionReportData:
        """Build the finished code on another copy of the batch, outside the run."""
        identity = ProfileIdentity(
            project_id=run.project_id,
            batch_id=uuid.uuid4(),
            run_id=run.id,
            job_id=uuid.uuid4(),
            attempt=1,
        )
        original = BatchManifest.model_validate_json(
            self.storage.manifest_path(run.project_id, run.batch_id).read_bytes()
        )
        files = []
        for entry in original.files:
            with (raw_dir / entry.filename).open("rb") as stream:
                digest, size = self.storage.save_raw(
                    self.storage.raw_path(run.project_id, identity.batch_id, entry.filename), stream
                )
            files.append(entry.model_copy(update={"sha256": digest, "size_bytes": size}))
        manifest = original.model_copy(update={"batch_id": identity.batch_id, "files": files})
        self.storage.write_manifest(run.project_id, identity.batch_id, manifest.canonical_bytes())
        self.storage.mark_ready(run.project_id, identity.batch_id, manifest.digest())
        result = run_dbt_build(
            SandboxJob(
                identity=identity,
                code_version_id=code.id,
                code_dir=code.storage_path,
                code_hash=code.code_hash,
                tests_hash=code.tests_hash,
                manifest=manifest,
                variables={"batch_id": str(identity.batch_id), "loaded_at": "2026-01-01 00:00:00"},
            ),
            Limits(
                timeout_seconds=WORKER.run_timeout_seconds,
                cpu_seconds=WORKER.run_cpu_seconds,
                memory_mb=WORKER.run_memory_mb,
                max_file_mb=WORKER.run_max_file_mb,
                max_processes=WORKER.run_max_processes,
            ),
            storage=self.storage,
            duckdb_limits=DuckDBLimits(
                threads=WORKER.duckdb_threads,
                memory_mb=WORKER.duckdb_memory_mb,
                max_temp_mb=WORKER.duckdb_max_temp_mb,
            ),
        )
        return ExecutionReportData.model_validate(result)

    def missed_faults(self, code: CodeVersion, run: PipelineRun) -> list[str]:
        """Build once per fault, two at a time; these builds are judged, never timed."""
        with tempfile.TemporaryDirectory(dir=self.storage.root) as folder:
            clean_dir = Path(folder) / "clean"
            copy_batch(self.task, self.raw_dir, clean_dir)
            batches_to_build = [clean_dir]
            for seed, (name, fault) in enumerate(sorted(self.task.faults.items())):
                batches_to_build.append(Path(folder) / name)
                inject(clean_dir, batches_to_build[-1], name, fault, seed)
            with ThreadPoolExecutor(max_workers=FAULT_BUILDS) as pool:
                clean, *faulty = pool.map(partial(self.build_again, code, run), batches_to_build)
        return [
            path.name
            for path, report in zip(batches_to_build[1:], faulty, strict=True)
            if not detects_fault(clean, report)
        ]

    async def score(self, variant: str, *, faults: bool) -> TaskScore:
        score = TaskScore(task_id=self.task.task_id, variant=variant, agents=self.agents)
        graph, context = build_graph(InMemorySaver()), self.context()
        run = await self.drive(graph, context)
        score.error = run.error
        score.completed = run.status is RunStatus.WAITING_CODE_APPROVAL
        score.questions_asked, score.open_assumptions = self.questions, self.assumptions
        score.prompt_tokens = self.llm.usage.prompt_tokens
        score.output_tokens = self.llm.usage.output_tokens
        state = (await graph.aget_state(thread_config(run.id))).values
        if state.get("design"):
            design = DataDesign.model_validate(state["design"])
            score.design_score = score_design(design, [self.task.reference_design()])
        if not state.get("execution_report"):
            return score
        report = ExecutionReportData.model_validate(state["execution_report"])
        baseline = ExecutionReportData.model_validate(state.get("baseline_report") or report)
        score.dbt_compiles = report.compiled
        score.completed = score.completed and build_failure(report) is None
        score.tests_pass_on_clean = passed_test_share(report)
        score.model_seconds = sum(model.seconds for model in report.models)
        score.rows_scanned = sum(model.rows_scanned or 0 for model in report.models)
        score.rows_scanned_before_optimizer = sum(
            model.rows_scanned or 0 for model in baseline.models
        )
        score.peak_memory_mb = max(
            ((model.peak_memory_bytes or 0) / 2**20 for model in report.models), default=0.0
        )
        async with self.factory() as session:
            code = await session.get_one(CodeVersion, uuid.UUID(state["code_version_id"]))
            attempts = await session.execute(
                select(
                    RewriteAttempt.model_name, RewriteAttempt.decision, RewriteAttempt.evidence
                ).where(RewriteAttempt.run_id == run.id)
            )
            score.fix_rounds = (
                await session.scalar(
                    select(func.count(CodeVersion.id)).where(
                        CodeVersion.run_id == run.id, CodeVersion.origin == "codegen"
                    )
                )
                or 1
            ) - 1
        score.rewrites, score.model_speedups, score.rewrite_search_seconds = rewrite_statistics(
            [(row[0], row[1], row[2]) for row in attempts]
        )
        config = (Path(code.storage_path) / "dag_config.json").read_bytes()
        score.dag_config_valid = DagConfig.model_validate_json(config).code_version_id == str(
            code.id
        )
        if score.completed:
            database = (
                self.storage.workspace_dir(
                    run.project_id, run.id, uuid.UUID(state["execution_job_id"])
                )
                / "attempt-0001"
                / DATABASE_NAME
            )
            score.wrong_answers = wrong_answers(self.task, design, database, report.catalog)
            score.answers_match = 1 - len(score.wrong_answers) / len(self.task.answers)
            if faults and self.task.faults:
                score.missed_faults = await asyncio.to_thread(self.missed_faults, code, run)
                score.fault_detection_rate = 1 - len(score.missed_faults) / len(self.task.faults)
        return score


def write_report(scores: list[TaskScore], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = [score.model_dump(mode="json") for score in scores]
    (out_dir / "scores.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    fields = list(TaskScore.model_fields)
    lines = [
        "# Evaluation results",
        "",
        "Conclusions only cover these datasets. Rows scanned and memory are resource figures.",
        "",
        "| Metric | " + " | ".join(f"{item.task_id} ({item.variant})" for item in scores) + " |",
        "|---|" + "---|" * len(scores),
    ]
    for field in fields:
        values = [row[field] for row in rows]
        cells = [f"{value:.3f}" if isinstance(value, float) else str(value) for value in values]
        lines.append(f"| {field} | " + " | ".join(cells) + " |")
    (out_dir / "scores.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


async def run_all(arguments: argparse.Namespace, tasks: list[EvalTask]) -> list[TaskScore]:
    settings = ApiSettings()
    if arguments.agents == "gemini" and not settings.gemini_api_key.get_secret_value():
        raise SystemExit("DATAFORGE_GEMINI_API_KEY is required for --agents gemini")
    engine = make_engine(settings.app_database_url)
    variants = VARIANTS if arguments.ablation else {"full": {}}
    scores = []
    try:
        for task in tasks:
            for name, switches in variants.items():
                started = time.perf_counter()
                with tempfile.TemporaryDirectory(prefix="dataforge-eval-") as folder:
                    evaluation = Evaluation(
                        task=task,
                        agents=arguments.agents,
                        raw_dir=arguments.data_root / task.raw_folder / "raw",
                        factory=make_sessionmaker(engine),
                        settings=settings.model_copy(update={"storage_root": Path(folder)}),
                        storage=Storage(Path(folder)),
                        **switches,
                    )
                    scores.append(await evaluation.score(name, faults=not arguments.skip_faults))
                write_report(scores, arguments.out)
                print(f"{task.task_id} {name}: {time.perf_counter() - started:.0f} s")
    finally:
        await engine.dispose()
    return scores


def main() -> None:
    parser = argparse.ArgumentParser(description="DataForge offline evaluation")
    parser.add_argument("--out", type=Path, default=Path("eval_results"))
    parser.add_argument("--data-root", type=Path, default=GOLDEN_ROOT)
    parser.add_argument("--agents", choices=("reference", "gemini"), default="gemini")
    parser.add_argument("--task", action="append", help="run only this task; may be repeated")
    parser.add_argument("--ablation", action="store_true")
    parser.add_argument("--skip-faults", action="store_true")
    parser.add_argument("--write-expected", action="store_true")
    arguments = parser.parse_args()
    tasks = [task for task in load_tasks() if not arguments.task or task.task_id in arguments.task]
    missing = [
        task.task_id
        for task in tasks
        if not (arguments.data_root / task.raw_folder / "raw").is_dir()
    ]
    tasks = [task for task in tasks if task.task_id not in missing]
    if missing:
        print(f"Skipped, raw files not found: {', '.join(missing)}")
    if arguments.write_expected:
        for task in tasks:
            write_expected(task, arguments.data_root / task.raw_folder / "raw")
        return
    scores = asyncio.run(run_all(arguments, tasks))
    raise SystemExit(0 if scores and all(score.completed for score in scores) else 1)


if __name__ == "__main__":
    main()

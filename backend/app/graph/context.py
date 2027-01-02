import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents import codegen, modeler, optimizer
from app.agents.llm import StructuredLLM
from app.agents.schemas import (
    CodegenOutput,
    DataDesign,
    GeneratedFile,
    ModelerOutput,
    OptimizerOutput,
    validate_design,
    validate_modeler_output,
)
from app.codegen.guard import check_design, check_generated_files
from app.codegen.project import AssembledProject, DagConfig, assemble_project
from app.core.config import ApiSettings, OptimizerBudget
from app.db.models import Batch, CodeVersion, PipelineRun, Project, SourceFile
from app.ingest.sniff import CsvReadConfig
from app.ingest.storage import Storage
from app.metabase.cards import join_problems
from app.profiler.schemas import DataProfile
from app.services.pipelines import register_approved
from app.versioning import canonical_json_hash


class DesignProposer(Protocol):
    async def __call__(
        self,
        *,
        request_text: str,
        profile: DataProfile,
        answers: list[dict[str, str]],
        returned_design: DataDesign | None,
        reviewer_feedback: str | None,
    ) -> ModelerOutput: ...


class CodeGenerator(Protocol):
    async def __call__(
        self,
        *,
        design: DataDesign,
        profile: DataProfile,
        previous_files: dict[str, str] | None,
        failure_report: str | None,
        reviewer_feedback: str | None,
    ) -> CodegenOutput: ...


class CodeAssembler(Protocol):
    async def __call__(
        self,
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        version: int,
        code_version_id: uuid.UUID,
        design: DataDesign,
        files: list[GeneratedFile],
    ) -> AssembledProject: ...


class RewriteProposer(Protocol):
    async def __call__(
        self, slowest: list[optimizer.ModelPerf], max_candidates: int, /
    ) -> OptimizerOutput: ...


class PipelineRegistrar(Protocol):
    async def __call__(self, project_id: uuid.UUID, code: CodeVersion, /) -> None: ...


class ExampleFinder(Protocol):
    async def __call__(self, design: DataDesign, /) -> list[str]: ...


JsonHasher = Callable[[Any], str]
DesignChecker = Callable[[DataDesign], list[str]]
ModelerOutputChecker = Callable[[ModelerOutput], list[str]]
GeneratedFilesChecker = Callable[[list[GeneratedFile]], list[str]]


async def no_code_generator(**_: Any) -> CodegenOutput:
    raise RuntimeError("No code generator is configured for this graph context")


async def no_code_assembler(**_: Any) -> AssembledProject:
    raise RuntimeError("No code assembler is configured for this graph context")


async def no_rewrites(_slowest: list[optimizer.ModelPerf], _limit: int, /) -> OptimizerOutput:
    return OptimizerOutput(proposals=[])


async def no_examples(_design: DataDesign, /) -> list[str]:
    return []


async def no_registration(_project_id: uuid.UUID, _code: CodeVersion, /) -> None:
    return None


def default_max_fix_attempts() -> int:
    return OptimizerBudget().max_fix_attempts


@dataclass(frozen=True)
class GraphContext:
    """Run-scoped dependencies handed to nodes through LangGraph's Runtime.

    Never checkpointed, so it is passed again on every invoke and resume.
    """

    sessionmaker: async_sessionmaker[AsyncSession]
    propose_design: DesignProposer
    hash_design: JsonHasher = canonical_json_hash
    check_design: DesignChecker = validate_design
    check_modeler_output: ModelerOutputChecker = validate_modeler_output
    generate_code: CodeGenerator = no_code_generator
    assemble_code: CodeAssembler = no_code_assembler
    check_generated_files: GeneratedFilesChecker = check_generated_files
    hash_report: JsonHasher = canonical_json_hash
    max_fix_attempts: int = field(default_factory=default_max_fix_attempts)
    propose_rewrites: RewriteProposer = no_rewrites
    budget: OptimizerBudget = field(default_factory=OptimizerBudget)
    register_pipeline: PipelineRegistrar = no_registration


def check_modeler_output(output: ModelerOutput) -> list[str]:
    """Structural checks first, then SQL vetting of every expression a tool will execute."""
    return validate_modeler_output(output) or (check_design(output.design) if output.design else [])


def make_code_assembler(
    sessionmaker: async_sessionmaker[AsyncSession], storage: Storage
) -> CodeAssembler:
    async def assemble_code(
        *,
        project_id: uuid.UUID,
        run_id: uuid.UUID,
        version: int,
        code_version_id: uuid.UUID,
        design: DataDesign,
        files: list[GeneratedFile],
    ) -> AssembledProject:
        async with sessionmaker() as session:
            project = await session.get_one(Project, project_id)
            run = await session.get_one(PipelineRun, run_id)
            batch = await session.get_one(Batch, run.batch_id)
            sources = await session.scalars(
                select(SourceFile).where(SourceFile.batch_id == batch.id)
            )
            read_configs = {
                source.filename: CsvReadConfig.model_validate(source.read_config)
                for source in sources
            }
        return await asyncio.to_thread(
            assemble_project,
            storage.code_dir(project_id, run_id, version),
            project_name=f"p_{project.slug.replace('-', '_')}",
            code_version=version,
            design=design,
            read_configs=read_configs,
            llm_files=files,
            dag_config=DagConfig(
                pipeline_id=project.slug,
                project_id=str(project_id),
                code_version_id=str(code_version_id),
                required_files=sorted(read_configs),
                schema_fingerprint=batch.schema_fingerprint or "",
            ),
        )

    return assemble_code


def make_graph_context(
    sessionmaker: async_sessionmaker[AsyncSession],
    llm: StructuredLLM,
    settings: ApiSettings,
    find_examples: ExampleFinder = no_examples,
) -> GraphContext:
    storage = Storage(settings.storage_root)

    async def propose_design(
        *,
        request_text: str,
        profile: DataProfile,
        answers: list[dict[str, str]],
        returned_design: DataDesign | None,
        reviewer_feedback: str | None,
    ) -> ModelerOutput:
        return await modeler.propose_design(
            llm,
            request_text=request_text,
            profile=profile,
            answers=answers,
            returned_design=returned_design,
            reviewer_feedback=reviewer_feedback,
            check=check_modeler_output,
            advise=join_problems,
        )

    async def generate_code(
        *,
        design: DataDesign,
        profile: DataProfile,
        previous_files: dict[str, str] | None,
        failure_report: str | None,
        reviewer_feedback: str | None,
    ) -> CodegenOutput:
        return await codegen.generate_models(
            llm,
            design=design,
            profile=profile,
            examples=await find_examples(design),
            previous_files=previous_files,
            failure_report=failure_report,
            reviewer_feedback=reviewer_feedback,
        )

    async def propose_rewrites(
        slowest: list[optimizer.ModelPerf], max_candidates: int, /
    ) -> OptimizerOutput:
        return await optimizer.propose_rewrites(llm, slowest=slowest, max_candidates=max_candidates)

    async def register_pipeline(project_id: uuid.UUID, code: CodeVersion, /) -> None:
        await asyncio.to_thread(register_approved, storage, project_id, code)

    return GraphContext(
        sessionmaker=sessionmaker,
        propose_design=propose_design,
        check_design=check_design,
        check_modeler_output=check_modeler_output,
        generate_code=generate_code,
        assemble_code=make_code_assembler(sessionmaker, storage),
        max_fix_attempts=settings.optimizer.max_fix_attempts,
        propose_rewrites=propose_rewrites,
        register_pipeline=register_pipeline,
        budget=settings.optimizer,
    )

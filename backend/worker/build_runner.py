"""Run generated code in the sandbox: job kinds "dbt_build" and "rewrite_benchmark"."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.codegen.project import project_hashes
from app.ingest.load_csv import stage_batch
from app.ingest.snapshot import checked_regular_path, verify_snapshot
from app.jobs.reports import (
    ExecutionReportData,
    RewriteBenchmarkData,
    RewriteMeasurement,
)
from app.versioning import read_tree
from worker.build_protocol import (
    DATABASE_NAME,
    MAX_RESPONSE_BYTES,
    REQUEST_NAME,
    RESPONSE_NAME,
    BenchmarkRequest,
    BuildRequest,
    SandboxJob,
)
from worker.runner import create_workspace, stage_inputs
from worker.sandbox import Limits, SandboxResult, run_sandboxed

if TYPE_CHECKING:
    from threading import Event

    from app.ingest.storage import Storage
    from worker.duckdb_runtime import DuckDBLimits

STDERR_NAME = "stderr.log"


class BuildExecutionError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(f"Sandbox execution failed: {code}")


def _run_child(
    workspace: Path,
    request: BuildRequest | BenchmarkRequest,
    limits: Limits,
    stop_event: Event | None,
) -> SandboxResult:
    (workspace / REQUEST_NAME).write_text(request.model_dump_json(), encoding="utf-8")
    entrypoint = Path(__file__).with_name("build_child.py").resolve(strict=True)
    result = run_sandboxed(
        [sys.executable, "-I", str(entrypoint)],
        workspace=workspace,
        limits=limits,
        stop_event=stop_event,
    )
    with (workspace / STDERR_NAME).open("a", encoding="utf-8") as stream:
        stream.write(result.stderr)
    if result.cancelled:
        raise BuildExecutionError("cancelled")
    if result.output_limited:
        raise BuildExecutionError("output_too_large")
    if result.returncode != 0 and not result.timed_out:
        raise BuildExecutionError("child_failed")
    return result


def _response(workspace: Path) -> bytes:
    path = workspace / RESPONSE_NAME
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RESPONSE_BYTES:
        raise BuildExecutionError("invalid_response")
    return path.read_bytes()


def _copy_code(job: SandboxJob, workspace: Path) -> None:
    """Copy exactly the stored version; a tree edited on disk no longer matches its hashes."""
    files = read_tree(Path(job.code_dir))
    if project_hashes(files) != (job.code_hash, job.tests_hash):
        raise BuildExecutionError("code_changed")
    for name, content in files.items():
        target = workspace / "project" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def run_dbt_build(
    job: SandboxJob,
    limits: Limits,
    *,
    storage: Storage,
    duckdb_limits: DuckDBLimits,
    stop_event: Event | None = None,
) -> dict[str, Any]:
    """Build one code version on one verified batch and return its evidence (FR-10, FR-11).

    Generated code that fails or exceeds its time budget is a normal result that goes
    back to Codegen; only a failure of the sandbox itself raises.
    """
    verify_snapshot(storage, job.manifest, job.manifest.digest())
    workspace = create_workspace(storage, job)
    stage_inputs(storage, job, workspace, stop_event)
    configs = {source.filename: source.read_config.model_dump() for source in job.manifest.files}
    stage_batch(workspace / "input", workspace / "raw", configs)
    shutil.rmtree(workspace / "input")
    _copy_code(job, workspace)
    request = BuildRequest(mode="build", variables=job.variables, limits=duckdb_limits)
    if _run_child(workspace, request, limits, stop_event).timed_out:
        report = ExecutionReportData(
            compiled=True,
            succeeded=False,
            error=f"The build exceeded its time budget of {limits.timeout_seconds} seconds",
        )
        return report.model_dump(mode="json")
    report = ExecutionReportData.model_validate_json(_response(workspace))
    if report.compiled:
        measured = _run_child(
            workspace, request.model_copy(update={"mode": "measure"}), limits, stop_event
        )
        if measured.timed_out:
            raise BuildExecutionError("measurement_timeout")
        report = ExecutionReportData.model_validate_json(_response(workspace))
    shutil.rmtree(workspace / "raw")
    return report.model_dump(mode="json")


def run_rewrite_benchmark(
    job: SandboxJob,
    limits: Limits,
    *,
    storage: Storage,
    duckdb_limits: DuckDBLimits,
    stop_event: Event | None = None,
) -> dict[str, Any]:
    """Measure rewrite candidates on a private copy of the database the build produced."""
    if job.build_database is None:
        raise BuildExecutionError("missing_database")
    database = checked_regular_path(storage, Path(job.build_database))
    workspace = create_workspace(storage, job)
    shutil.copyfile(database, workspace / DATABASE_NAME)
    request = BenchmarkRequest(
        variables=job.variables,
        limits=duckdb_limits,
        tasks=job.tasks,
        repeats=job.repeats,
        max_seconds=job.max_seconds,
    )
    result = _run_child(workspace, request, limits, stop_event)
    (workspace / DATABASE_NAME).unlink()
    if result.timed_out:
        benchmark = RewriteBenchmarkData(
            measurements=[
                RewriteMeasurement(
                    model_name=task.model_name,
                    source=candidate.source,
                    idea=candidate.idea,
                    candidate_sql=candidate.sql,
                    timed_out=True,
                )
                for task in job.tasks
                for candidate in task.candidates
            ]
        )
    else:
        benchmark = RewriteBenchmarkData.model_validate_json(_response(workspace))
    return benchmark.model_dump(mode="json")

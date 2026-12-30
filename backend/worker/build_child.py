"""Confined entrypoint for generated code: dbt build, measurement and rewrite benchmarks."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

    from app.jobs.reports import ExecutionReportData, RewriteMeasurement, RewriteTask
    from worker.build_protocol import BenchmarkRequest, BuildRequest

PASSED_MODEL = "success"


def _write_profile(workspace: Path, request: BuildRequest) -> None:
    import yaml

    limits = request.limits
    scratch = workspace / "duckdb-tmp"
    scratch.mkdir(exist_ok=True)
    profile = {
        "dataforge": {
            "target": "local",
            "outputs": {
                "local": {
                    "type": "duckdb",
                    "path": str(workspace / "warehouse.duckdb"),
                    "threads": limits.threads,
                    "config_options": {
                        "threads": limits.threads,
                        "memory_limit": f"{limits.memory_mb}MiB",
                        "temp_directory": str(scratch),
                        "max_temp_directory_size": f"{limits.max_temp_mb}MiB",
                        "autoinstall_known_extensions": "false",
                        "autoload_known_extensions": "false",
                    },
                }
            },
        }
    }
    directory = Path(os.environ["DBT_PROFILES_DIR"])
    (directory / "profiles.yml").write_text(yaml.safe_dump(profile), encoding="utf-8")


def _tested_model(node: Any) -> str:
    attached = getattr(node, "attached_node", None) or next(iter(node.depends_on.nodes), "unknown")
    return str(attached).rsplit(".", 1)[-1]


def _use_thread_locks() -> None:
    """Give dbt thread locks, because it only runs threads here.

    Its default process locks need /dev/shm and a helper process, and the filesystem
    policy of this child denies both.
    """
    from multiprocessing.context import BaseContext

    for name, factory in {"Lock": threading.Lock, "RLock": threading.RLock}.items():
        setattr(BaseContext, name, lambda _context, factory=factory: factory())


def build(workspace: Path, request: BuildRequest) -> ExecutionReportData:
    """Compile, then build models and tests with dbt; dbt alone decides pass or fail."""
    _use_thread_locks()
    from dbt.cli.main import dbtRunner

    from app.jobs.reports import DbtTestResult, ExecutionReportData, ModelMetrics

    _write_profile(workspace, request)
    common = [
        "--project-dir",
        str(workspace / "project"),
        "--vars",
        json.dumps({**request.variables, "raw_dir": str(workspace / "raw")}),
        "--no-use-colors",
        "--no-send-anonymous-usage-stats",
    ]
    runner = dbtRunner()
    started = time.perf_counter()
    compiled = runner.invoke(["compile", *common])
    if not compiled.success:
        if compiled.exception is not None:
            traceback.print_exception(compiled.exception)
        nodes = getattr(compiled.result, "results", None) or []
        messages = [str(item.message) for item in nodes if item.message]
        error = "; ".join(messages) or str(compiled.exception or "dbt compile failed")
        return ExecutionReportData(compiled=False, succeeded=False, error=error)
    outcome = runner.invoke(["build", *common])
    report = ExecutionReportData(
        compiled=True,
        succeeded=outcome.success,
        total_seconds=time.perf_counter() - started,
        variables=request.variables,
        error=str(outcome.exception) if outcome.exception else None,
    )
    for item in getattr(outcome.result, "results", None) or []:
        status = str(item.status)
        if item.node.resource_type == "test":
            report.tests.append(
                DbtTestResult(
                    test_name=item.node.name,
                    model_name=_tested_model(item.node),
                    status=status,
                    failures=item.failures or 0,
                    message=item.message if status == "error" else None,
                )
            )
        else:
            report.models.append(
                ModelMetrics(
                    model_name=item.node.name,
                    status=status,
                    seconds=item.execution_time,
                    message=None if status == PASSED_MODEL else item.message,
                )
            )
    return report


def _connect(workspace: Path, request: BuildRequest | BenchmarkRequest) -> DuckDBPyConnection:
    import duckdb

    limits = request.limits
    scratch = workspace / "duckdb-tmp"
    scratch.mkdir(exist_ok=True)
    return duckdb.connect(
        str(workspace / "warehouse.duckdb"),
        config={
            "threads": str(limits.threads),
            "memory_limit": f"{limits.memory_mb}MiB",
            "temp_directory": str(scratch),
            "max_temp_directory_size": f"{limits.max_temp_mb}MiB",
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
        },
    )


def _catalog(connection: DuckDBPyConnection) -> dict[str, dict[str, str]]:
    catalog: dict[str, dict[str, str]] = {}
    rows = connection.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema IN ('bronze', 'silver', 'mart') ORDER BY table_name, ordinal_position"
    ).fetchall()
    for table, column, kind in rows:
        catalog.setdefault(table, {})[column] = kind
    return catalog


def _check_cards(
    connection: DuckDBPyConnection, project: Path, report: ExecutionReportData
) -> None:
    """Run every approved card against the mart so a missing column fails before gate 2."""
    import duckdb

    from app.agents.schemas import DataDesign
    from app.jobs.reports import DbtTestResult
    from app.metabase.cards import CardError, card_query, fan_out_sql

    design = DataDesign.model_validate_json((project / "design.json").read_bytes())
    marts = design.mart_tables()
    catalog = {name: columns for name, columns in report.catalog.items() if name in marts}
    facts = {metric.name: metric.fact_table for metric in design.metrics}
    for card in design.dashboard.cards:
        message = None
        try:
            query = card_query(
                design, card, catalog, schema="mart", dialect="duckdb", with_filters=False
            )
            connection.execute(query.sql).fetchall()
            kept = connection.execute(fan_out_sql(design, card, catalog, schema="mart")).fetchone()
            if kept != (True,):
                message = "Joining the declared relationships multiplies fact rows"
        except (CardError, duckdb.Error) as exc:
            message = str(exc)
        report.tests.append(
            DbtTestResult(
                test_name=f"dashboard_card_{card.key}",
                model_name=facts[card.metric],
                status="pass" if message is None else "error",
                failures=0 if message is None else 1,
                message=message,
            )
        )


def measure(workspace: Path, request: BuildRequest) -> ExecutionReportData:
    """Replay each built model with the DuckDB profiler for rows scanned and peak memory.

    The time per model stays the one dbt reported; the replay only adds resources.
    """
    from app.jobs.reports import ExecutionReportData
    from worker.duckdb_metrics import profiled

    report = ExecutionReportData.model_validate_json((workspace / "response.json").read_bytes())
    target = Path(os.environ["DBT_TARGET_PATH"])
    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    compiled = {
        node["name"]: node.get("compiled_code")
        for node in manifest["nodes"].values()
        if node["resource_type"] == "model"
    }
    with _connect(workspace, request) as connection:
        for model in report.models:
            sql = compiled.get(model.model_name)
            if model.status == PASSED_MODEL and sql:
                model.rows_scanned, model.peak_memory_bytes = profiled(
                    connection, sql, workspace / "profile.json"
                )
        report.catalog = _catalog(connection)
        for name in report.catalog:
            if name.startswith("quarantine_"):
                row = connection.execute(f'SELECT count(*) FROM silver."{name}"').fetchone()
                report.quarantine_counts[name] = row[0] if row else 0
        if report.succeeded:
            _check_cards(connection, workspace / "project", report)
    return report


def _within(connection: DuckDBPyConnection, seconds: float, action: Any) -> Any:
    timer = threading.Timer(max(seconds, 0.001), connection.interrupt)
    timer.start()
    try:
        return action()
    finally:
        timer.cancel()


def _measure_task(
    connection: DuckDBPyConnection,
    workspace: Path,
    request: BenchmarkRequest,
    task: RewriteTask,
    relations: dict[str, str],
    deadline: float,
) -> list[RewriteMeasurement]:
    import duckdb

    from app.codegen.refs import bind
    from app.compare.benchmark import measure as sample
    from app.compare.multiset import compare_queries
    from app.jobs.reports import RewriteMeasurement
    from worker.duckdb_metrics import materialize, profiled

    profile = workspace / "profile.json"
    original = bind(task.original_sql, relations=relations, variables=request.variables)
    baseline = sample(lambda: materialize(connection, original), request.repeats)
    scanned, _ = profiled(connection, original, profile)
    results = []
    for candidate in task.candidates:
        result = RewriteMeasurement(
            model_name=task.model_name,
            source=candidate.source,
            idea=candidate.idea,
            candidate_sql=candidate.sql,
            baseline=baseline,
            baseline_rows_scanned=scanned,
        )
        results.append(result)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result.timed_out = True
            continue

        def evaluate(sql: str = candidate.sql, result: RewriteMeasurement = result) -> None:
            bound = bind(sql, relations=relations, variables=request.variables)
            result.equivalence = compare_queries(connection, original, bound)
            if result.equivalence.equivalent:
                result.candidate = sample(lambda: materialize(connection, bound), request.repeats)
                result.candidate_rows_scanned, _ = profiled(connection, bound, profile)

        try:
            _within(connection, remaining, evaluate)
        except duckdb.InterruptException:
            result.timed_out = True
        except (duckdb.Error, KeyError) as exc:
            result.run_error = f"{type(exc).__name__}: {exc}"
    return results


def benchmark(workspace: Path, request: BenchmarkRequest) -> Any:
    """Compare and time candidates on one database, engine and resource configuration."""
    from app.jobs.reports import RewriteBenchmarkData

    deadline = time.monotonic() + request.max_seconds
    with _connect(workspace, request) as connection:
        relations = {
            name: f'"{schema}"."{name}"'
            for schema, name in connection.execute(
                "SELECT table_schema, table_name FROM information_schema.tables "
                "WHERE table_schema IN ('bronze', 'silver', 'mart')"
            ).fetchall()
        }
        measurements = [
            measurement
            for task in request.tasks
            for measurement in _measure_task(
                connection, workspace, request, task, relations, deadline
            )
        ]
    return RewriteBenchmarkData(measurements=measurements)


def main() -> int:
    sys.dont_write_bytecode = True
    try:
        backend = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(backend))
        from worker.filesystem import confine_profile_filesystem

        workspace = Path.cwd().resolve(strict=True)
        confine_profile_filesystem(workspace, backend)
        from worker.build_protocol import BenchmarkRequest, BuildRequest

        raw = json.loads((workspace / "request.json").read_bytes())
        if raw["mode"] == "benchmark":
            result = benchmark(workspace, BenchmarkRequest.model_validate(raw))
        else:
            request = BuildRequest.model_validate(raw)
            result = (build if request.mode == "build" else measure)(workspace, request)
        (workspace / "response.json").write_text(result.model_dump_json(), encoding="utf-8")
        return 0
    except Exception as exc:
        sys.stderr.write(f"Build child failed: {type(exc).__name__}: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

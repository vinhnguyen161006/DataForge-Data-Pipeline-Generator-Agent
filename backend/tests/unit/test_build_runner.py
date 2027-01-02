"""Real dbt builds and rewrite benchmarks inside the confined child."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from app.agents.modeler import finish_star, with_dashboard
from app.agents.schemas import Band, DimensionTable, StarDesign, validate_design
from app.codegen.project import DagConfig, assemble_project
from app.codegen.refs import to_plain_sql
from app.jobs.reports import (
    ExecutionReportData,
    RewriteBenchmarkData,
    RewriteCandidate,
    RewriteTask,
)
from tests.profile_jobs import make_profile_job
from tests.sales import FCT_ORDERS, SALES_CSV, sales_design, sales_files
from worker.build_protocol import DATABASE_NAME, SandboxJob
from worker.build_runner import BuildExecutionError, run_dbt_build, run_rewrite_benchmark
from worker.duckdb_runtime import DuckDBLimits
from worker.sandbox import Limits

if TYPE_CHECKING:
    from pathlib import Path

    from app.agents.schemas import DataDesign, GeneratedFile
    from app.ingest.storage import Storage

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux confined build child")

LIMITS = Limits(
    timeout_seconds=120, cpu_seconds=120, memory_mb=2048, max_file_mb=256, max_processes=4096
)
DUCKDB = DuckDBLimits(threads=2, memory_mb=256, max_temp_mb=256)
VARIABLES = {"batch_id": "batch-1", "loaded_at": "2026-01-10 00:00:00"}


def make_build_job(
    root: Path, files: list[GeneratedFile] | None = None, design: DataDesign | None = None
) -> tuple[Storage, SandboxJob]:
    storage, profile = make_profile_job(root, SALES_CSV)
    identity = profile.identity
    code_version_id = uuid4()
    project = assemble_project(
        storage.code_dir(identity.project_id, identity.run_id, 1),
        project_name="sales",
        code_version=1,
        design=design or sales_design(),
        read_configs={file.filename: file.read_config for file in profile.manifest.files},
        llm_files=files or sales_files(),
        dag_config=DagConfig(
            pipeline_id="sales",
            project_id=str(identity.project_id),
            code_version_id=str(code_version_id),
            required_files=sorted(SALES_CSV),
            schema_fingerprint="0" * 64,
        ),
    )
    return storage, SandboxJob(
        identity=identity,
        code_version_id=code_version_id,
        code_dir=project.root,
        code_hash=project.code_hash,
        tests_hash=project.tests_hash,
        manifest=profile.manifest,
        variables=VARIABLES,
    )


def build(storage: Storage, job: SandboxJob) -> ExecutionReportData:
    return ExecutionReportData.model_validate(
        run_dbt_build(job, LIMITS, storage=storage, duckdb_limits=DUCKDB)
    )


def test_bands_are_written_joined_and_charted_in_their_order(tmp_path: Path) -> None:
    design = sales_design()
    design.dimensions.append(
        DimensionTable(
            name="dim_amount_band",
            business_key=["amount_band"],
            source_table="orders",
            attributes=[],
            bands=[
                Band(label="<10", condition="amount < 10"),
                Band(label="Buyer's 10+", condition="amount >= 10"),
            ],
            rationale="Order size.",
        )
    )
    design.facts[0].dimension_keys.append("amount_band")
    star = StarDesign.model_validate(design.model_dump(exclude={"dashboard"}))
    card = design.dashboard.cards[-1].model_copy(
        update={"key": "revenue_by_band", "type": "bar", "dimension": "amount_band"}
    )
    design.dashboard.cards.append(card)
    design = with_dashboard(finish_star(star), design.dashboard)
    assert validate_design(design) == []
    fact = FCT_ORDERS.replace(
        "o.amount\n", f"o.amount,\n    {design.dimensions[-1].band_expression} AS amount_band\n"
    )
    files = [
        file.model_copy(update={"content": fact}) if file.path.endswith("fct_orders.sql") else file
        for file in sales_files()
    ]

    storage, job = make_build_job(tmp_path, files, design)
    report = build(storage, job)

    assert report.succeeded, report
    assert {test.status for test in report.tests} == {"pass"}
    assert "dashboard_card_revenue_by_band" in {test.test_name for test in report.tests}
    assert report.catalog["dim_amount_band"] == {"amount_band": "VARCHAR", "sort_order": "INTEGER"}


def test_build_reports_every_metric_and_benchmarks_rewrites(tmp_path: Path) -> None:
    storage, job = make_build_job(tmp_path)
    report = build(storage, job)

    assert report.compiled, report.error
    assert report.succeeded, report
    assert {model.status for model in report.models} == {"success"}
    assert len(report.models) == 7
    assert all(model.peak_memory_bytes is not None for model in report.models)
    orders = next(model for model in report.models if model.model_name == "fct_orders")
    assert orders.rows_scanned == 3
    assert {test.status for test in report.tests} == {"pass"}
    assert {"dashboard_card_revenue_by_city", "dashboard_card_revenue_total"} <= {
        test.test_name for test in report.tests
    }
    assert report.quarantine_counts == {"quarantine_orders": 1}
    assert report.catalog["dim_customer"] == {"customer_id": "VARCHAR", "city": "VARCHAR"}

    identity = job.identity
    workspace = (
        storage.workspace_dir(identity.project_id, identity.run_id, identity.job_id)
        / "attempt-0001"
    )
    original = to_plain_sql(FCT_ORDERS)
    benchmark_job = job.model_copy(
        update={
            "identity": identity.model_copy(update={"job_id": uuid4()}),
            "build_database": str(workspace / DATABASE_NAME),
            "repeats": 3,
            "max_seconds": 30,
            "tasks": [
                RewriteTask(
                    model_name="fct_orders",
                    original_sql=original,
                    candidates=[
                        RewriteCandidate(source="rule", idea="same", sql=original),
                        RewriteCandidate(
                            source="llm", idea="drops a row", sql=f"{original} WHERE o.order_id > 1"
                        ),
                        RewriteCandidate(
                            source="llm", idea="broken", sql="SELECT missing FROM __ref__.nowhere"
                        ),
                    ],
                )
            ],
        }
    )
    result = RewriteBenchmarkData.model_validate(
        run_rewrite_benchmark(benchmark_job, LIMITS, storage=storage, duckdb_limits=DUCKDB)
    )
    same, wrong, broken = result.measurements
    assert same.equivalence is not None
    assert same.equivalence.equivalent
    assert same.candidate is not None
    assert wrong.equivalence is not None
    assert not wrong.equivalence.equivalent
    assert wrong.candidate is None
    assert broken.run_error is not None


def test_failing_model_and_failing_test_are_reported(tmp_path: Path) -> None:
    files = sales_files()
    files[4].content = files[4].content.replace("o.amount", "o.amount * -1 AS amount")
    report = build(*make_build_job(tmp_path / "tests", files))
    assert report.compiled
    assert not report.succeeded
    assert {t.model_name for t in report.tests if t.status == "fail"} == {"fct_orders"}

    files = sales_files()
    files[4].content = files[4].content.replace("o.amount", "o.no_such_column")
    report = build(*make_build_job(tmp_path / "models", files))
    broken = next(model for model in report.models if model.model_name == "fct_orders")
    assert broken.status == "error"
    assert "no_such_column" in (broken.message or "")


def test_edited_code_no_longer_matches_its_version(tmp_path: Path) -> None:
    storage, job = make_build_job(tmp_path)
    model = tmp_path / job.code_dir / "models/mart/fct_orders.sql"
    model.write_text(FCT_ORDERS.replace("order_id,", "order_id AS id,"), encoding="utf-8")
    with pytest.raises(BuildExecutionError, match="code_changed"):
        build(storage, job)


def test_generated_sql_cannot_read_outside_the_workspace(tmp_path: Path) -> None:
    secret = tmp_path / "secret.csv"
    secret.write_text("password\nhunter2\n")
    files = sales_files()
    files[3].content = f"SELECT * FROM read_csv('{secret}')"
    report = build(*make_build_job(tmp_path / "store", files))
    assert report.compiled
    blocked = next(model for model in report.models if model.model_name == "dim_customer")
    assert blocked.status == "error"
    assert "hunter2" not in report.model_dump_json()

from pathlib import Path

import duckdb
import pytest
import yaml
from langgraph.runtime import Runtime

from app.agents.schemas import GeneratedFile
from app.codegen.bronze import bronze_model_sql
from app.codegen.guard import check_generated_files
from app.codegen.tests import schema_yml
from app.graph.design_store import DesignNotApprovedError
from app.graph.nodes import codegen_node
from app.ingest.sniff import CsvReadConfig
from tests.sales import sales_design
from worker.sandbox import build_env


def test_sandbox_env_has_no_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sandbox environment excludes both prefixed and generic database credentials."""
    for key in ("DATAFORGE_APP_DATABASE_URL", "DATAFORGE_WAREHOUSE_DSN", "PGPASSWORD"):
        monkeypatch.setenv(key, "fixture-parent-only")
    env = build_env(tmp_path)
    assert not any(key.startswith("DATAFORGE_") for key in env)
    assert "PGPASSWORD" not in env
    with pytest.raises(ValueError, match="Unsupported or invalid"):
        build_env(tmp_path, {"UNLISTED_VALUE": "fixture-parent-only"})


def test_codegen_guard_rejects_file_access() -> None:
    bad_file = GeneratedFile(
        path="models/silver/bad.sql", content="SELECT * FROM read_csv('secret.csv');"
    )
    violations = check_generated_files([bad_file])
    assert len(violations) > 0
    assert any("read_csv" in v for v in violations)


def test_codegen_guard_rejects_bad_paths() -> None:
    bad_path = GeneratedFile(path="../models/mart/hacked.sql", content="SELECT 1")
    violations = check_generated_files([bad_path])
    assert len(violations) > 0
    assert any("relative traversal" in v for v in violations)


def test_codegen_guard_accepts_valid_code() -> None:
    good_file = GeneratedFile(
        path="models/mart/good.sql",
        content="{{ config(materialized='table') }}\nSELECT * FROM {{ ref('silver_users') }}",
    )
    violations = check_generated_files([good_file])
    assert len(violations) == 0


def test_tests_generated_only_from_approved_constraints() -> None:
    design = sales_design()
    names = {
        name
        for content in schema_yml(design).values()
        for model in yaml.safe_load(content)["models"]
        for test in model["data_tests"]
        for name in test
    }
    assert "dataforge_unique_combination" in names
    bare = design.model_copy(update={"constraints": [], "cleaning_rules": []})
    assert not [
        test
        for content in schema_yml(bare).values()
        for model in yaml.safe_load(content)["models"]
        for test in model.get("data_tests", [])
    ]


def test_bronze_keeps_leading_zeros(tmp_path: Path) -> None:
    (tmp_path / "codes.csv").write_text("code\n00123\n", encoding="utf-8")
    sql = bronze_model_sql("codes.csv", CsvReadConfig()).replace(
        "{{ config(materialized='table') }}", ""
    )
    values = {"raw_dir": tmp_path.as_posix(), "batch_id": "b", "loaded_at": "2026-01-01 00:00:00"}
    for name, value in values.items():
        sql = sql.replace(f"{{{{ var('{name}') }}}}", value)
    assert duckdb.sql(sql).select("code").fetchall() == [("00123",)]


async def test_codegen_refused_before_design_approval() -> None:
    with pytest.raises(DesignNotApprovedError):
        await codegen_node({"design_approved": False}, Runtime())

import json
import shutil
from collections.abc import Mapping
from pathlib import Path

import jinja2
from pydantic import BaseModel

from app.agents.schemas import DataDesign, GeneratedFile
from app.codegen.bands import band_models
from app.codegen.bronze import bronze_models
from app.codegen.tests import schema_yml
from app.ingest import load_csv
from app.ingest.sniff import CsvReadConfig
from app.versioning import hash_file_map, read_tree

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "templates" / "dbt_project"
LOADER_PATH = Path(load_csv.__file__)


class DagConfig(BaseModel):
    pipeline_id: str
    project_id: str
    code_version_id: str
    schedule: str | None = "@daily"
    required_files: list[str]
    schema_fingerprint: str
    dbt_threads: int = 2


class AssembledProject(BaseModel):
    root: str
    code_hash: str
    tests_hash: str
    files: list[str]


def is_test_file(path: str) -> bool:
    return path.endswith("/_schema.yml") or path.startswith("macros/")


def project_hashes(files: Mapping[str, bytes]) -> tuple[str, str]:
    """Return (code hash, tests hash) of a project tree, as bound by an approval."""
    tests = {path: content for path, content in files.items() if is_test_file(path)}
    code = {path: content for path, content in files.items() if path not in tests}
    return hash_file_map(code), hash_file_map(tests)


def assemble_project(
    dest: Path,
    *,
    project_name: str,
    code_version: int,
    design: DataDesign,
    read_configs: dict[str, CsvReadConfig],
    llm_files: list[GeneratedFile],
    dag_config: DagConfig,
    threads: int = 2,
) -> AssembledProject:
    """Write one complete dbt project version to dest and hash it."""
    if dest.exists():
        shutil.rmtree(dest)
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATE_DIR),
        autoescape=True,
        variable_start_string="[[",
        variable_end_string="]]",
        undefined=jinja2.StrictUndefined,
    )
    contents = {
        "design.json": design.model_dump_json(indent=2),
        "dag_config.json": dag_config.model_dump_json(indent=2),
        "read_configs.json": json.dumps(
            {name: config.model_dump() for name, config in sorted(read_configs.items())}, indent=2
        ),
        "dbt_project.yml": env.get_template("dbt_project.yml.j2").render(
            project_name=project_name, code_version=code_version
        ),
        "profiles.yml": env.get_template("profiles.yml.j2").render(threads=threads),
        **{
            path.relative_to(TEMPLATE_DIR).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted((TEMPLATE_DIR / "macros").glob("*.sql"))
        },
        "scripts/load_csv.py": LOADER_PATH.read_text(encoding="utf-8"),
        **bronze_models(read_configs),
        **band_models(design),
        **{file.path: file.content for file in llm_files},
        **schema_yml(design),
    }
    for path, content in contents.items():
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    code_hash, tests_hash = project_hashes(read_tree(dest))
    return AssembledProject(
        root=str(dest), code_hash=code_hash, tests_hash=tests_hash, files=sorted(contents)
    )

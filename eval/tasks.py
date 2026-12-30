"""Evaluation tasks: a request, its raw files and hand-written reference answers."""

import json
from pathlib import Path

import duckdb
from pydantic import BaseModel, Field

from app.agents.schemas import DataDesign, GeneratedFile
from app.profiler.profile import quote_identifier

GOLDEN_ROOT = Path(__file__).parent / "golden"
MODEL_LAYERS = ("silver", "mart")


class GoldenAnswer(BaseModel):
    """One result the request asks for: a value, or a value per dimension member.

    `sql` is written by hand over the raw files, independently of any dbt model.
    """

    name: str
    question: str
    sql: str


class Fault(BaseModel):
    """Where to inject one deliberate error; `value` is only used by some faults."""

    file: str
    column: str
    value: str = ""


class EvalTask(BaseModel):
    task_id: str
    dataset: str
    raw_folder: str
    request_text: str
    clarification: str
    files: list[str]
    answers: list[GoldenAnswer]
    faults: dict[str, Fault] = Field(default_factory=dict)
    fault_sample: dict[str, int] = Field(default_factory=dict)
    root: Path

    def reference_design(self) -> DataDesign:
        path = self.root / "reference" / "design.json"
        return DataDesign.model_validate_json(path.read_bytes())

    def reference_models(self) -> list[GeneratedFile]:
        models = self.root / "reference" / "models"
        return [
            GeneratedFile(
                path=f"models/{path.relative_to(models).as_posix()}",
                content=path.read_text(encoding="utf-8"),
            )
            for layer in MODEL_LAYERS
            for path in sorted((models / layer).glob("*.sql"))
        ]

    def expected_path(self, answer: GoldenAnswer) -> Path:
        return self.root / "expected" / f"{answer.name}.csv"


def load_tasks(root: Path = GOLDEN_ROOT) -> list[EvalTask]:
    return [
        EvalTask.model_validate({**json.loads(path.read_bytes()), "root": path.parent})
        for path in sorted(root.glob("*/task.json"))
    ]


def write_expected(task: EvalTask, raw_dir: Path) -> None:
    """Recompute the stored answers from the raw files with the hand-written SQL."""
    with duckdb.connect() as connection:
        for name in task.files:
            view = quote_identifier(Path(name).stem)
            source = str(raw_dir / name).replace("'", "''")
            connection.execute(
                f"CREATE VIEW {view} AS SELECT * FROM read_csv('{source}', all_varchar = true)"
            )
        for answer in task.answers:
            target = task.expected_path(answer)
            target.parent.mkdir(exist_ok=True)
            destination = str(target).replace("'", "''")
            connection.execute(
                f"COPY (SELECT * FROM ({answer.sql}) ORDER BY ALL) TO '{destination}' (HEADER)"
            )

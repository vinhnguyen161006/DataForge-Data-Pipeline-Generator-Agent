"""Deterministic scores of one finished pipeline (project guide section 7)."""

from collections import Counter
from pathlib import Path

import duckdb
from pydantic import BaseModel, Field

from app.agents.schemas import DataDesign
from app.compare.benchmark import TimingSamples
from app.compare.multiset import compare_queries
from app.jobs.reports import PASSED_TESTS, ExecutionReportData
from app.metabase.cards import CardError, card_metrics, card_query
from tasks import EvalTask

GRAIN_WEIGHT, KEY_WEIGHT, RELATIONSHIP_WEIGHT = 20, 15, 15


class TaskScore(BaseModel):
    """One row per task and variant; counts and seconds, never money."""

    task_id: str
    variant: str
    agents: str
    completed: bool = False
    error: str | None = None
    dbt_compiles: bool = False
    dag_config_valid: bool = False
    answers_match: float = 0.0
    wrong_answers: list[str] = Field(default_factory=list)
    design_score: float = 0.0
    tests_pass_on_clean: float = 0.0
    fault_detection_rate: float | None = None
    missed_faults: list[str] = Field(default_factory=list)
    model_seconds: float = 0.0
    model_speedups: dict[str, float] = Field(default_factory=dict)
    rows_scanned: int = 0
    rows_scanned_before_optimizer: int = 0
    peak_memory_mb: float = 0.0
    rewrites: dict[str, int] = Field(default_factory=dict)
    rewrite_search_seconds: float = 0.0
    fix_rounds: int = 0
    questions_asked: int = 0
    open_assumptions: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0


def _share(found: int, total: int) -> float:
    return found / total if total else 1.0


def _keys(design: DataDesign) -> set[frozenset[str]]:
    keys = {frozenset(key.columns) for key in design.keys if key.kind != "business"}
    keys |= {frozenset(item.columns) for item in design.constraints if item.kind == "unique"}
    return keys | {frozenset(dimension.business_key) for dimension in design.dimensions}


def _links(design: DataDesign) -> set[tuple[frozenset[str], frozenset[str]]]:
    return {
        (frozenset(link.child_columns), frozenset(link.parent_columns))
        for link in design.relationships
    }


def _grains(design: DataDesign) -> set[tuple[str, frozenset[str]]]:
    """A fact's checkable grain: its main source and the key that identifies one row."""
    keys = {key.table: frozenset(key.columns) for key in design.keys if key.kind != "business"} | {
        item.model: frozenset(item.columns) for item in design.constraints if item.kind == "unique"
    }
    return {
        (fact.source_tables[0].lower(), keys.get(fact.name, frozenset())) for fact in design.facts
    }


def score_design(design: DataDesign, golden: list[DataDesign]) -> float:
    """Score the machine-checkable half of the rubric, 0 to 100, against the best golden match.

    Grain, keys and relationships are compared by columns and sources, not by table names.
    Metrics wording, cleaning, dashboard and ambiguity handling still need human graders.
    """
    best = 0.0
    for reference in golden:
        score = (
            GRAIN_WEIGHT * _share(len(_grains(design) & _grains(reference)), len(reference.facts))
            + KEY_WEIGHT * _share(len(_keys(design) & _keys(reference)), len(_keys(reference)))
            + RELATIONSHIP_WEIGHT
            * _share(len(_links(design) & _links(reference)), len(_links(reference)))
        )
        best = max(best, score)
    return 100 * best / (GRAIN_WEIGHT + KEY_WEIGHT + RELATIONSHIP_WEIGHT)


def _comparable(sql: str, columns: list[str]) -> str:
    """Cast a result to (member text, value) so names and numeric types do not matter."""
    names = ", ".join(f"c{index}" for index in range(len(columns)))
    casts = [f"CAST(c{index} AS VARCHAR) AS m{index}" for index in range(len(columns) - 1)]
    casts.append(f"CAST(c{len(columns) - 1} AS DOUBLE) AS value")
    return f"SELECT {', '.join(casts)} FROM ({sql}) AS q({names})"


def wrong_answers(
    task: EvalTask, design: DataDesign, database: Path, catalog: dict[str, dict[str, str]]
) -> list[str]:
    """Check 1 of 2: output against the reference answers, never against another output.

    An answer counts when any dashboard card returns exactly the expected rows.
    """
    marts = {name: columns for name, columns in catalog.items() if name in design.mart_tables()}
    wrong = []
    with duckdb.connect(str(database), read_only=True) as connection:
        cards = []
        answered = [
            card.model_copy(update={"type": "bar", "metric": name, "second_metric": None})
            if card.type in {"combo", "scatter", "bar", "table"}
            else card
            for card in design.dashboard.cards
            for name in [item.name for item in card_metrics(design, card)]
        ]
        for card in answered:
            try:
                query = card_query(
                    design, card, marts, schema="mart", dialect="duckdb", with_filters=False
                )
            except CardError:
                continue
            cards.append(query.sql)
        for answer in task.answers:
            path = str(task.expected_path(answer)).replace("'", "''")
            expected = f"SELECT * FROM read_csv('{path}', header = true)"
            width = len(connection.execute(f"DESCRIBE {expected}").fetchall())
            columns = ["member"] * (width - 1) + ["value"]
            matches = any(
                len(connection.execute(f"DESCRIBE {sql}").fetchall()) == width
                and compare_queries(
                    connection, _comparable(sql, columns), _comparable(expected, columns)
                ).equivalent
                for sql in cards
            )
            if not matches:
                wrong.append(answer.name)
    return wrong


def passed_test_share(report: ExecutionReportData) -> float:
    return _share(sum(test.status in PASSED_TESTS for test in report.tests), len(report.tests))


def detects_fault(clean: ExecutionReportData, faulty: ExecutionReportData) -> bool:
    """A fault is caught when a test newly reports it or more rows reach quarantine."""
    if not faulty.succeeded:
        return True
    before = {test.test_name: test.failures for test in clean.tests}
    if any(test.failures > before.get(test.test_name, 0) for test in faulty.tests):
        return True
    return any(
        count > clean.quarantine_counts.get(name, 0)
        for name, count in faulty.quarantine_counts.items()
    )


def rewrite_statistics(attempts: list[tuple[str, str, dict]]) -> tuple[dict, dict, float]:
    """Return (count per decision, speedup per kept model, seconds spent measuring)."""
    decisions = Counter(decision for _, decision, _ in attempts)
    speedups: dict[str, float] = {}
    seconds = 0.0
    for model, decision, evidence in attempts:
        samples = [
            TimingSamples.model_validate(evidence[side])
            for side in ("baseline", "candidate")
            if evidence.get(side)
        ]
        seconds += sum(sum(sample.seconds) for sample in samples)
        if decision == "kept" and evidence.get("speed"):
            speed = evidence["speed"]
            ratio = speed["baseline_median"] / speed["candidate_median"]
            speedups[model] = max(ratio, speedups.get(model, 0.0))
    return dict(decisions), speedups, seconds

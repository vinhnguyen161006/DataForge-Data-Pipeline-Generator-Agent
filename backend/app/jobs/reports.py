import re

from pydantic import BaseModel, Field

from app.compare.benchmark import TimingSamples
from app.compare.multiset import ComparisonResult

MODEL_PASSED = "success"
PASSED_TESTS = frozenset({"pass", "warn"})
ERROR_KIND = re.compile(r"^[ \t]*(?:\w+Exception: )?((?:[A-Za-z]+ )+Error):", re.MULTILINE)
SCHEMA_ERRORS = frozenset({"Binder Error", "Catalog Error", "Parser Error"})
CAST_TARGET = re.compile(
    r"to ([A-Z][A-Z0-9_]*(?:\(\d+(?:,\d+)?\))?) when casting from source column (\w+)"
)
DATA_ERROR_HINTS = (
    "Could not convert string",
    "Could not parse string",
    "invalid date field format",
    "invalid timestamp field format",
    "out of range",
    "Overflow",
    "Duplicate key",
    "More than one row returned by a subquery",
)


def without_data_values(message: str) -> str:
    """Return an error text that may be sent to an LLM (principle 2).

    DuckDB quotes cell values in every error raised while reading data, so of those only
    the error kind, fixed phrases, the target type and the column name are kept. Errors
    about the query itself quote nothing but SQL. The execution report keeps the original.
    """
    kind = ERROR_KIND.search(message)
    if kind is None or kind[1] in SCHEMA_ERRORS:
        return message
    parts = [hint for hint in DATA_ERROR_HINTS if hint in message]
    casts = CAST_TARGET.findall(message)
    if casts:
        parts.append("to {} from source column {}".format(*casts[-1]))
    parts.append("data values hidden")
    return f"{message[: kind.end()].strip()} {', '.join(parts)}"


class ModelMetrics(BaseModel):
    model_name: str
    status: str
    seconds: float
    rows_scanned: int | None = None
    peak_memory_bytes: int | None = None
    message: str | None = None


class DbtTestResult(BaseModel):
    test_name: str
    model_name: str
    status: str
    failures: int
    message: str | None = None


class ExecutionReportData(BaseModel):
    """Result of a sandbox "dbt_build" job, written by the worker and judged by the graph."""

    compiled: bool
    succeeded: bool
    models: list[ModelMetrics] = Field(default_factory=list)
    tests: list[DbtTestResult] = Field(default_factory=list)
    quarantine_counts: dict[str, int] = Field(default_factory=dict)
    total_seconds: float = 0.0
    error: str | None = None
    catalog: dict[str, dict[str, str]] = Field(default_factory=dict)
    variables: dict[str, str] = Field(default_factory=dict)


def build_failure(report: ExecutionReportData) -> str | None:
    """Return why a sandbox build failed, or None when compile, models and tests all passed.

    Silver tests only warn, because silver quarantines bad rows; the Reviewer sees them.
    Codegen reads this text to repair the code, so it never contains data values.
    """
    problems = [
        f"model {model.model_name}: {model.status}"
        + (f": {without_data_values(model.message)}" if model.message else "")
        for model in report.models
        if model.status != MODEL_PASSED
    ]
    problems += [
        f"test {test.test_name} on {test.model_name}: {test.status}, {test.failures} failing rows"
        + (f": {without_data_values(test.message)}" if test.message else "")
        for test in report.tests
        if test.status not in PASSED_TESTS
    ]
    if not report.compiled:
        problems.insert(0, "dbt compile failed")
    if report.error:
        problems.insert(0, without_data_values(report.error))
    if report.succeeded and not problems:
        return None
    return "; ".join(problems) or "dbt build did not succeed"


class RewriteCandidate(BaseModel):
    source: str
    idea: str
    sql: str


class RewriteTask(BaseModel):
    """One slow model with its candidates, all in the plain SQL form of app.codegen.refs."""

    model_name: str
    original_sql: str
    candidates: list[RewriteCandidate]


class RewriteMeasurement(BaseModel):
    """Raw sandbox evidence for one candidate; the API process turns it into a judgement."""

    model_name: str
    source: str
    idea: str
    candidate_sql: str
    run_error: str | None = None
    timed_out: bool = False
    equivalence: ComparisonResult | None = None
    baseline: TimingSamples | None = None
    candidate: TimingSamples | None = None
    baseline_rows_scanned: int | None = None
    candidate_rows_scanned: int | None = None


class RewriteBenchmarkData(BaseModel):
    """Result of a sandbox "rewrite_benchmark" job."""

    measurements: list[RewriteMeasurement]

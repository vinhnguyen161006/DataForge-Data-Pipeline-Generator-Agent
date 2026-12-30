import re
from collections import Counter

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.agents.schemas import DataDesign, GeneratedFile, validate_design
from app.codegen.refs import REF_SCHEMA, VAR_PREFIX, to_plain_sql

ALLOWED_PATH = re.compile(r"models/(silver|mart)/[a-z][a-z0-9_]{0,62}\.sql")
JINJA_MARKERS = ("{{", "}}", "{%", "%}", "{#", "#}")
DENIED_FUNCTION_CLASSES = re.compile(
    r"Current|Session|Local(time|timestamp)|Read|Rand|Uuid|Load|Http|AI|ML|Generate(Text|Emb)"
)
ALLOWED_UNKNOWN_FUNCTIONS = frozenset(
    [
        "age",
        "arg_max",
        "arg_min",
        "century",
        "chr",
        "date_part",
        "datepart",
        "dayname",
        "decade",
        "ends_with",
        "epoch",
        "epoch_ms",
        "epoch_us",
        "even",
        "first",
        "format",
        "hash",
        "isfinite",
        "isinf",
        "isnan",
        "isodow",
        "isoyear",
        "last",
        "list_aggregate",
        "list_avg",
        "list_contains",
        "list_count",
        "list_distinct",
        "list_max",
        "list_min",
        "list_sort",
        "list_sum",
        "make_timestamp",
        "prefix",
        "printf",
        "product",
        "regexp_extract_all",
        "string_split",
        "strip_accents",
        "suffix",
        "to_days",
        "to_hours",
        "to_minutes",
        "to_months",
        "to_seconds",
        "to_years",
        "trunc",
        "try_strptime",
        "weekday",
        "yearweek",
    ]
)
FORBIDDEN_NODES = (
    exp.DDL,
    exp.DML,
    exp.Command,
    exp.Copy,
    exp.Attach,
    exp.Detach,
    exp.Drop,
    exp.Alter,
    exp.Pragma,
    exp.Set,
    exp.Use,
    exp.Into,
    exp.Placeholder,
    exp.Parameter,
    exp.TableSample,
)


class GuardViolation(ValueError):
    pass


def _denied_function(node: exp.Func) -> str | None:
    if isinstance(node, exp.Anonymous):
        name = node.name.lower()
        return None if name in ALLOWED_UNKNOWN_FUNCTIONS else name
    if DENIED_FUNCTION_CLASSES.match(type(node).__name__):
        return node.sql_name().lower()
    return None


def _node_problems(root: exp.Expr, relations: set[str]) -> list[str]:
    """Check every node; tables must be ref() targets, CTEs or explicitly named relations."""
    ctes = {cte.alias.lower() for cte in root.find_all(exp.CTE)}
    problems = []
    for node in root.walk():
        if isinstance(node, FORBIDDEN_NODES) and not isinstance(node, exp.Query):
            problems.append(f"statement '{node.key}' is not allowed")
        elif isinstance(node, exp.Table):
            if not isinstance(node.this, exp.Identifier):
                if not isinstance(node.this, exp.GenerateSeries):
                    problems.append(f"table function '{node.this.key}' is not allowed")
            elif node.catalog or (
                node.db != REF_SCHEMA and (node.db or node.name.lower() not in ctes | relations)
            ):
                problems.append(f"table '{node.name}' must come from ref() or a CTE")
        elif isinstance(node, exp.Func) and (name := _denied_function(node)):
            problems.append(f"function '{name}' is not allowed")
        elif isinstance(node, exp.Column) and node.name.startswith(VAR_PREFIX):
            problems.append("var() must be wrapped in single quotes")
    return problems


def check_paths(files: list[GeneratedFile]) -> list[str]:
    """Only flat silver and mart model paths; dbt also requires unique file names."""
    violations = []
    for file in files:
        path = file.path
        if path.startswith(("/", "\\")) or ".." in path:
            violations.append(f"Invalid relative traversal in path: {path}")
        elif not ALLOWED_PATH.fullmatch(path):
            violations.append(f"Path not allowed, use models/silver/ or models/mart/: {path}")
    names = Counter(file.path.rsplit("/", 1)[-1] for file in files)
    violations += [f"Duplicate path {name}" for name, count in names.items() if count > 1]
    return violations


def check_sql(file: GeneratedFile) -> list[str]:
    """Allow one read-only query over refs, written with the strict Jinja subset."""
    sql = to_plain_sql(file.content)
    if any(marker in sql for marker in JINJA_MARKERS):
        return [
            f"Jinja in {file.path} is limited to ref('model'), "
            "var('loaded_at'), var('batch_id') and config(materialized='table')"
        ]
    try:
        statements = sqlglot.parse(sql, read="duckdb")
    except SqlglotError as exc:
        return [f"SQL parse error in {file.path}: {exc}"]
    if len(statements) != 1 or statements[0] is None:
        return [f"Exactly one query is required in {file.path}"]
    if not isinstance(statements[0], exp.Query):
        return [f"Only a SELECT query is allowed in {file.path}"]
    return [f"{problem} in {file.path}" for problem in _node_problems(statements[0], set())]


def check_generated_files(files: list[GeneratedFile]) -> list[str]:
    violations = [] if files else ["No model files were generated"]
    violations += check_paths(files)
    for file in files:
        violations += check_sql(file)
    return violations


def check_expression(sql: str, relations: set[str]) -> list[str]:
    """Vet a scalar expression from a design before it is rendered into tests or cards."""
    if any(marker in sql for marker in JINJA_MARKERS):
        return ["Jinja is not allowed"]
    try:
        parsed = sqlglot.parse_one(f"SELECT {sql}", read="duckdb")
    except SqlglotError as exc:
        return [f"cannot be parsed: {exc}"]
    if (
        not isinstance(parsed, exp.Select)
        or len(parsed.expressions) != 1
        or parsed.args.get("from_")
    ):
        return ["must be a single SQL expression"]
    return _node_problems(parsed, relations)


def check_design(design: DataDesign) -> list[str]:
    """Structural design checks plus SQL vetting of every expression a tool will execute."""
    problems = validate_design(design)
    relations = {name.lower() for name in design.mart_tables()}
    expressions = [(f"Metric {metric.name}", metric.expression) for metric in design.metrics]
    expressions += [
        (f"Cleaning rule on {rule.table}", rule.condition)
        for rule in design.cleaning_rules
        if rule.action == "fail_pipeline"
    ]
    for constraint in design.constraints:
        label = f"Constraint {constraint.kind} on {constraint.model}"
        if constraint.kind == "expression":
            expression = constraint.params.get("expression")
            if not isinstance(expression, str) or not expression.strip():
                problems.append(f"{label} requires params.expression")
            else:
                expressions.append((label, expression))
        elif constraint.kind == "relationship":
            targets = constraint.params.get("to_columns")
            if (
                constraint.params.get("to_model") not in design.mart_tables()
                or not isinstance(targets, list)
                or len(targets) != len(constraint.columns)
            ):
                problems.append(f"{label} requires params.to_model and matching to_columns")
        elif constraint.kind == "accepted_values" and (
            len(constraint.columns) != 1 or not isinstance(constraint.params.get("values"), list)
        ):
            problems.append(f"{label} requires one column and a params.values list")
        if any(marker in constraint.model_dump_json() for marker in ("{{", "{%")):
            problems.append(f"{label} cannot contain Jinja")
    for label, sql in expressions:
        problems += [f"{label}: {problem}" for problem in check_expression(sql, relations)]
    return problems

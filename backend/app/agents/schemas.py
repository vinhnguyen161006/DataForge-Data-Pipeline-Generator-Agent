from typing import Literal

import sqlglot
from pydantic import BaseModel, Field
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.ingest.filenames import required_filenames

PAIRED_METRICS = ("combo", "scatter", "bar")
PAIRED_DIMENSIONS = ("heatmap", "line", "bar")
UNKNOWN_MEMBER = "Unknown"


class Justified(BaseModel):
    rationale: str = Field(min_length=1, description="Short justification for this choice")
    open_questions: list[str] = Field(
        description="Unresolved questions for human review; use [] if none",
        default_factory=list,
    )


class FactTable(Justified):
    name: str
    grain: str = Field(
        min_length=1, description="Exactly what one row represents, including its identifying scope"
    )
    source_tables: list[str]
    measures: list[str]
    dimension_keys: list[str]
    rationale: str = Field(
        min_length=1,
        description="Why this fact table and its grain fit the business requirements",
    )


class Band(BaseModel):
    label: str = Field(min_length=1, description="Group name shown to readers, e.g. 50-99")
    condition: str = Field(
        min_length=1, description="SQL condition over columns of the fact, e.g. price < 100"
    )


class DimensionTable(Justified):
    """A dimension with `bands` groups a number: the system writes its table, in that order."""

    name: str
    business_key: list[str]
    source_table: str
    attributes: list[str]
    bands: list[Band] = Field(
        default_factory=list,
        description="Only to group a number: every group in display order; the first match wins",
    )

    @property
    def members(self) -> list[str]:
        """The labels in display order, closed by the unknown member; [] when not a band."""
        labels = [band.label for band in self.bands if band.label != UNKNOWN_MEMBER]
        return [*labels, UNKNOWN_MEMBER] if labels else []

    @property
    def band_expression(self) -> str | None:
        """The CASE a fact uses to compute the label, or None when not a band."""
        if not self.members:
            return None
        branches = " ".join(
            f"WHEN {band.condition} THEN {exp.Literal.string(band.label).sql(dialect='duckdb')}"
            for band in self.bands
        )
        return f"CASE {branches} ELSE '{UNKNOWN_MEMBER}' END"


class KeyDefinition(Justified):
    table: str
    columns: list[str]
    kind: Literal["primary", "business", "composite"]


class RelationshipDefinition(Justified):
    child_table: str
    child_columns: list[str]
    parent_table: str
    parent_columns: list[str]
    cardinality: Literal["many_to_one", "one_to_one"]


class MetricDefinition(Justified):
    name: str
    definition: str = Field(description="Business definition, e.g. revenue after refunds")
    expression: str = Field(description="SQL expression over the mart, e.g. sum(net_amount)")
    fact_table: str
    format: Literal["number", "percent"] = Field(
        default="number", description="percent when the expression returns a fraction of 1"
    )


class CleaningRule(Justified):
    table: str
    columns: list[str] = Field(default_factory=list)
    condition: str = Field(description="SQL predicate that identifies violating rows")
    action: Literal["quarantine", "fail_pipeline", "set_default", "deduplicate"]
    default_value: str | None = None


class UpdatePolicy(Justified):
    mode: Literal["snapshot_replace"] = "snapshot_replace"
    required_files: list[str] = Field(description="Files that must be present before a batch runs")


class CardPlan(BaseModel):
    key: str = Field(description="Stable logical key so retries update instead of duplicating")
    title: str
    type: Literal["kpi", "line", "bar", "combo", "heatmap", "table", "scatter"]
    metric: str
    dimension: str | None = None
    second_metric: str | None = Field(
        default=None,
        description="Combo: line over the bars. Scatter: vertical axis. Bar: second bar per group",
    )
    second_dimension: str | None = Field(
        default=None, description="Heatmap: columns. Line or bar: one series per value"
    )

    def metric_names(self) -> list[str]:
        second = self.second_metric if self.type in PAIRED_METRICS else None
        return [name for name in (self.metric, second) if name]

    def dimension_names(self) -> list[str]:
        if self.type == "kpi":
            return []
        second = self.second_dimension if self.type in PAIRED_DIMENSIONS else None
        return [name for name in (self.dimension, second) if name]


class CardSpec(CardPlan):
    page: str | None = Field(default=None, description="Title of the page that shows the card")


class DashboardPage(BaseModel):
    title: str
    question: str = Field(description="The business question this page answers, in one sentence")


class PagePlan(DashboardPage):
    cards: list[CardPlan] = Field(min_length=1)


class DashboardRequirements(Justified):
    pages: list[DashboardPage] = Field(default_factory=list)
    metrics: list[str]
    dimensions: list[str]
    filters: list[str]
    cards: list[CardSpec] = Field(min_length=1)


class DashboardPlan(Justified):
    """The answer of the Dashboard Designer: cards inside their page, so none is left without."""

    pages: list[PagePlan] = Field(min_length=1)
    filters: list[str]


class Constraint(BaseModel):
    layer: Literal["silver", "mart"]
    model: str
    columns: list[str]
    kind: Literal["not_null", "unique", "accepted_values", "relationship", "expression"]
    params: dict[str, str | list[str]] = Field(default_factory=dict)
    evidence: str | None = None


class StarDesign(BaseModel):
    """Everything of a design except its dashboard."""

    facts: list[FactTable] = Field(min_length=1)
    dimensions: list[DimensionTable]
    keys: list[KeyDefinition] = Field(min_length=1)
    relationships: list[RelationshipDefinition]
    metrics: list[MetricDefinition] = Field(min_length=1)
    cleaning_rules: list[CleaningRule]
    update_policy: UpdatePolicy
    constraints: list[Constraint]
    assumptions: list[str] = Field(default_factory=list)

    def mart_tables(self) -> set[str]:
        return {fact.name for fact in self.facts} | {item.name for item in self.dimensions}


class DataDesign(StarDesign):
    """Reviewed at gate 1. Only approved `constraints` ever become mandatory tests."""

    dashboard: DashboardRequirements


class ClarificationQuestion(BaseModel):
    topic: Literal["grain", "metric", "key", "cleaning", "update", "dashboard", "other"]
    question: str
    why: str = Field(description="Why the statistical profile is not enough to decide")
    options: list[str] = Field(default_factory=list)


class StarOutput(BaseModel):
    design: StarDesign | None = None
    questions: list[ClarificationQuestion] = Field(default_factory=list)


class ModelerOutput(BaseModel):
    design: DataDesign | None = None
    questions: list[ClarificationQuestion] = Field(default_factory=list)


class GeneratedFile(BaseModel):
    path: str = Field(description="Path inside the dbt project, e.g. models/mart/fct_orders.sql")
    content: str


class CodegenOutput(BaseModel):
    files: list[GeneratedFile]
    notes: list[str] = Field(default_factory=list)


class RewriteProposal(BaseModel):
    model_name: str
    candidate_sql: str
    idea: str


class OptimizerOutput(BaseModel):
    proposals: list[RewriteProposal]


def band_problems(dimension: DimensionTable) -> list[str]:
    """Each label of a band needs its own condition, or its rows join to nothing."""
    label = f"Band {dimension.name}"
    if len(dimension.business_key) != 1:
        return [f"{label} requires one business key column, which holds the label"]
    labels = [band.label for band in dimension.bands]
    if len(labels) != len(set(labels)):
        return [f"{label} cannot contain duplicate labels"]
    problems = []
    for band in dimension.bands:
        try:
            sqlglot.parse_one(band.condition, read="duckdb")
        except SqlglotError:
            problems.append(f"{label} requires a valid SQL condition for {band.label}")
    return problems


def validate_design(design: DataDesign) -> list[str]:
    """Check business references and structural consistency before gate-1 approval."""
    problems: list[str] = []

    def require_names(label: str, names: list[str], *, allow_empty: bool = False) -> None:
        if not allow_empty and not names:
            problems.append(f"{label} cannot be empty")
        if any(not name.strip() for name in names):
            problems.append(f"{label} cannot contain blank names")
        if len(names) != len(set(names)):
            problems.append(f"{label} cannot contain duplicate names")

    mart_tables = [fact.name for fact in design.facts] + [
        dimension.name for dimension in design.dimensions
    ]
    require_names("Mart tables", mart_tables)
    sources = {source for fact in design.facts for source in fact.source_tables} | {
        dimension.source_table for dimension in design.dimensions
    }
    tables = set(mart_tables) | sources
    for fact in design.facts:
        require_names(f"Sources of {fact.name}", fact.source_tables)
        require_names(f"Measures of {fact.name}", fact.measures, allow_empty=True)
        require_names(f"Dimension keys of {fact.name}", fact.dimension_keys, allow_empty=True)
        if not fact.grain.strip():
            problems.append(f"Grain of {fact.name} cannot be blank")
    for dimension in design.dimensions:
        require_names(f"Business key of {dimension.name}", dimension.business_key)
        require_names(f"Attributes of {dimension.name}", dimension.attributes, allow_empty=True)
        if not dimension.source_table.strip():
            problems.append(f"Source of {dimension.name} cannot be blank")
        if dimension.members:
            problems += band_problems(dimension)
    for key in design.keys:
        if key.table not in tables:
            problems.append(f"Key references unknown table {key.table}")
        require_names(f"Key columns of {key.table}", key.columns)
    for relationship in design.relationships:
        if relationship.child_table not in tables or relationship.parent_table not in tables:
            problems.append(
                "Relationship references an unknown table: "
                f"{relationship.child_table} to {relationship.parent_table}"
            )
        require_names("Child relationship columns", relationship.child_columns)
        require_names("Parent relationship columns", relationship.parent_columns)
        if len(relationship.child_columns) != len(relationship.parent_columns):
            problems.append("Relationship column counts must match")
    metric_names = [metric.name for metric in design.metrics]
    require_names("Metrics", metric_names)
    fact_names = {fact.name for fact in design.facts}
    for metric in design.metrics:
        if metric.fact_table not in fact_names:
            problems.append(f"Metric {metric.name} references an unknown fact")
        if not metric.definition.strip() or not metric.expression.strip():
            problems.append(f"Metric {metric.name} requires a definition and expression")
    for rule in design.cleaning_rules:
        if rule.table not in tables:
            problems.append(f"Cleaning rule references unknown table {rule.table}")
        if not rule.condition.strip():
            problems.append("Cleaning rule condition cannot be blank")
        if rule.action == "set_default" and rule.default_value is None:
            problems.append("A set_default rule requires a default value")
    require_names("Required files", design.update_policy.required_files)
    try:
        required_filenames(design.update_policy.required_files)
    except ValueError as exc:
        problems.append(str(exc))
    metrics = set(metric_names)
    require_names("Dashboard metrics", design.dashboard.metrics)
    if not set(design.dashboard.metrics) <= metrics:
        problems.append("Dashboard references an unknown metric")
    facts_of = {metric.name: metric.fact_table for metric in design.metrics}
    pages = [page.title for page in design.dashboard.pages]
    require_names("Dashboard pages", pages, allow_empty=True)
    require_names("Dashboard card keys", [card.key for card in design.dashboard.cards])
    for card in design.dashboard.cards:
        if not set(card.metric_names()) <= metrics & set(design.dashboard.metrics):
            problems.append(f"Card {card.key} references an unknown dashboard metric")
        if not card.title.strip():
            problems.append(f"Card {card.key} requires a title")
        if card.type != "kpi" and (
            not card.dimension
            or not set(card.dimension_names()) <= set(design.dashboard.dimensions)
        ):
            problems.append(f"Card {card.key} requires a declared dashboard dimension")
        if pages and card.page not in pages:
            problems.append(f"Card {card.key} requires a page out of {', '.join(pages)}")
        if (card.type in {"combo", "scatter"} or card.second_metric in card.metric_names()) and (
            card.second_metric in {None, "", card.metric}
            or len({facts_of.get(name) for name in card.metric_names()}) > 1
        ):
            problems.append(
                f"{card.type.capitalize()} card {card.key} requires a second_metric that differs "
                "from its metric and uses the same fact table"
            )
        if len(card.metric_names()) > 1 and len(card.dimension_names()) > 1:
            problems.append(
                f"Card {card.key} can have a second_metric or a second_dimension, not both"
            )
        if card.type == "heatmap" and len(card.dimension_names()) < 2:
            problems.append(f"Heatmap card {card.key} requires a second_dimension")
        if len(card.dimension_names()) != len(set(card.dimension_names())):
            problems.append(
                f"Card {card.key} requires a second_dimension that differs from its dimension"
            )
    for constraint in design.constraints:
        allowed = sources if constraint.layer == "silver" else set(mart_tables)
        if constraint.model not in allowed:
            problems.append(
                f"Constraint references unknown {constraint.layer} model {constraint.model}; "
                f"use one of {', '.join(sorted(allowed))}"
            )
        require_names(
            "Constraint columns", constraint.columns, allow_empty=constraint.kind == "expression"
        )
    justified = [
        *design.facts,
        *design.dimensions,
        *design.keys,
        *design.relationships,
        *design.metrics,
        *design.cleaning_rules,
        design.update_policy,
        design.dashboard,
    ]
    for choice in justified:
        if not choice.rationale.strip():
            problems.append("Every design decision requires a rationale")
        if choice.open_questions:
            problems.append("Resolve open questions before approving a design")
    return problems


def validate_modeler_output(output: ModelerOutput) -> list[str]:
    """Require a design or unambiguous questions; never accept both or neither."""
    if (output.design is not None) == bool(output.questions):
        return ["Return either a design or clarification questions, exclusively."]
    if output.design is not None:
        return validate_design(output.design)
    questions = [question.question for question in output.questions]
    if any(not question.strip() for question in questions):
        return ["Clarification questions cannot be blank"]
    if len(questions) != len(set(questions)):
        return ["Clarification questions must be distinct"]
    if any(not question.why.strip() for question in output.questions):
        return ["Clarification questions require a reason"]
    return []

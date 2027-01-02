"""Deterministic card SQL, shared by the sandbox check, the publisher and the export bundle."""

import json
from collections import deque
from typing import Any

import sqlglot
from pydantic import BaseModel
from sqlglot import exp

from app.agents.schemas import CardSpec, DataDesign, MetricDefinition, RelationshipDefinition

Catalog = dict[str, dict[str, str]]
CARD_DISPLAY = {
    "kpi": "scalar",
    "line": "line",
    "bar": "bar",
    "combo": "combo",
    "heatmap": "table",
    "table": "table",
    "scatter": "scatter",
}
HEATMAP_COLORS = ["#FFFFFF", "#509EE3"]
SORT_COLUMN = "sort_order"
ORDERED_TYPES = ("DATE", "TIMESTAMP")
MAX_TABLE_METRICS = 8


class CardError(ValueError):
    """The approved design cannot be answered from the mart that was built."""


class CardQuery(BaseModel):
    key: str
    title: str
    kind: str
    page: str | None
    display: str
    metric: str
    dimension: str | None
    second_metric: str | None = None
    second_dimension: str | None = None
    other_metrics: list[str] = []
    percent: list[str] = []
    sql: str
    filters: list[str]


class _Star:
    """Resolve names to mart columns reachable from one fact through declared relationships."""

    def __init__(self, design: DataDesign, fact: str, catalog: Catalog):
        if fact not in catalog:
            raise CardError(f"Fact table {fact} was not built")
        self.fact = fact
        self.catalog = catalog
        self.paths: dict[str, list[RelationshipDefinition]] = {fact: []}
        queue = deque([fact])
        while queue:
            table = queue.popleft()
            for relationship in design.relationships:
                parent = relationship.parent_table
                if (
                    relationship.child_table == table
                    and parent in catalog
                    and parent not in self.paths
                ):
                    self.paths[parent] = [*self.paths[table], relationship]
                    queue.append(parent)
        self.relationships = design.relationships
        self.used: list[RelationshipDefinition] = []

    def _use(self, table: str) -> None:
        self.used += [step for step in self.paths[table] if step not in self.used]

    def column(self, name: str) -> exp.Column:
        table, _, column = name.rpartition(".")
        for candidate in [table] if table else self.paths:
            columns = {item.lower(): item for item in self.catalog.get(candidate, {})}
            if candidate in self.paths and column.lower() in columns:
                self._use(candidate)
                return exp.column(columns[column.lower()], table=candidate, quoted=True)
        raise CardError(f"Column {name} is not reachable from {self.fact}")

    def sort_key(self, column: exp.Column) -> exp.Column | None:
        """Return the sort column of the band this column belongs to, or None."""
        owners = [column.table] + [
            step.parent_table
            for step in self.relationships
            if step.child_table == column.table
            and [name.lower() for name in step.child_columns] == [column.name.lower()]
            and step.parent_table in self.paths
        ]
        for table in owners:
            if SORT_COLUMN in self.catalog[table]:
                self._use(table)
                return exp.column(SORT_COLUMN, table=table, quoted=True)
        return None

    def is_ordered(self, column: exp.Column) -> bool:
        return self.catalog[column.table][column.name].upper().startswith(ORDERED_TYPES)

    def metric(self, expression: str, schema: str) -> exp.Expr:
        tree = sqlglot.parse_one(expression, read="duckdb")
        for column in list(tree.find_all(exp.Column)):
            if column.find_ancestor(exp.Subquery) is None:
                name = f"{column.table}.{column.name}" if column.table else column.name
                resolved = self.column(name)
                if column is tree:
                    tree = resolved
                else:
                    column.replace(resolved)
        for table in tree.find_all(exp.Table):
            if table.name not in self.catalog:
                raise CardError(f"Metric reads unknown table {table.name}")
            table.set("db", exp.to_identifier(schema, quoted=True))
        return tree

    def joins(self, query: exp.Select, schema: str) -> exp.Select:
        for step in self.used:
            condition = exp.and_(
                *(
                    exp.EQ(
                        this=exp.column(child, table=step.child_table, quoted=True),
                        expression=exp.column(parent, table=step.parent_table, quoted=True),
                    )
                    for child, parent in zip(step.child_columns, step.parent_columns, strict=True)
                )
            )
            query = query.join(_table(step.parent_table, schema), on=condition, join_type="left")
        return query


def _table(name: str, schema: str) -> exp.Table:
    return exp.table_(name, db=schema, quoted=True)


def card_metrics(design: DataDesign, card: CardSpec) -> list[MetricDefinition]:
    """Return the metrics a card shows; a table adds the other metrics of the same fact."""
    defined = {item.name: item for item in design.metrics}
    metrics = [defined[name] for name in card.metric_names()]
    if card.type == "table":
        metrics += [
            item
            for item in design.metrics
            if item.fact_table == metrics[0].fact_table and item is not metrics[0]
        ]
    return metrics[:MAX_TABLE_METRICS]


def card_query(
    design: DataDesign,
    card: CardSpec,
    catalog: Catalog,
    *,
    schema: str,
    dialect: str,
    with_filters: bool,
) -> CardQuery:
    """Render the query of one card over the mart: its dimensions, then its metrics.

    Bands and dates keep their own order; other categories are ranked by the metric.

    With filters, each dashboard filter that the fact can reach becomes an optional
    Metabase clause; without them the same query runs as plain SQL.
    """
    metrics = card_metrics(design, card)
    star = _Star(design, metrics[0].fact_table, catalog)
    values = [star.metric(metric.expression, schema) for metric in metrics]
    names = card.dimension_names()
    dimensions = [star.column(name) for name in names]
    sort_keys = [star.sort_key(column) for column in dimensions]
    ranked = len(dimensions) == 1 and (
        card.type == "table"
        or (card.type == "bar" and sort_keys[0] is None and not star.is_ordered(dimensions[0]))
    )
    filters: dict[str, exp.Column] = {}
    for name in design.dashboard.filters if with_filters else []:
        try:
            filters[name.rpartition(".")[2]] = star.column(name)
        except CardError:
            continue
    query = exp.select(
        *(
            exp.alias_(column.copy(), name, quoted=True)
            for name, column in zip(names, dimensions, strict=True)
        ),
        *(
            exp.alias_(value, metric.name, quoted=True)
            for metric, value in zip(metrics, values, strict=True)
        ),
    )
    query = star.joins(query.from_(_table(star.fact, schema)), schema)
    sql = query.sql(dialect=dialect, pretty=True)
    if filters:
        clauses = "\n".join(
            f"[[AND CAST({column.sql(dialect=dialect)} AS TEXT) = {{{{{name}}}}}]]"
            for name, column in filters.items()
        )
        sql += f"\nWHERE 1 = 1\n{clauses}"
    if names:
        groups = ", ".join(str(index + 1) for index in range(len(names)))
        order = [
            f"MIN({key.sql(dialect=dialect)})" if key is not None else str(index + 1)
            for index, key in enumerate(sort_keys)
        ]
        if ranked:
            order = ["2 DESC NULLS LAST"]
        sql += f"\nGROUP BY {groups}\nORDER BY {', '.join(order)}"
    return CardQuery(
        key=card.key,
        title=card.title,
        kind=card.type,
        page=card.page,
        display=CARD_DISPLAY[card.type],
        metric=card.metric,
        dimension=names[0] if names else None,
        second_metric=card.metric_names()[1] if len(card.metric_names()) > 1 else None,
        second_dimension=names[1] if len(names) > 1 else None,
        other_metrics=[item.name for item in metrics[1:]] if card.type == "table" else [],
        percent=[item.name for item in metrics if item.format == "percent"],
        sql=sql,
        filters=list(filters),
    )


def _declared_columns(design: DataDesign) -> Catalog:
    columns = {fact.name: [*fact.measures, *fact.dimension_keys] for fact in design.facts} | {
        item.name: [*item.business_key, *item.attributes] for item in design.dimensions
    }
    for key in design.keys:
        columns.get(key.table, []).extend(key.columns)
    for relationship in design.relationships:
        columns.get(relationship.child_table, []).extend(relationship.child_columns)
    return {table: dict.fromkeys(names, "") for table, names in columns.items()}


def join_problems(design: DataDesign) -> list[str]:
    """List relationships that miss the parent key, and columns a fact does not have or reach."""
    keys: dict[str, list[set[str]]] = {}
    for key in design.keys:
        keys.setdefault(key.table, []).append(set(key.columns))
    for dimension in design.dimensions:
        if set(dimension.business_key) not in keys.setdefault(dimension.name, []):
            keys[dimension.name].append(set(dimension.business_key))
    problems = [
        f"Relationship {item.child_table} to {item.parent_table} joins on "
        f"{', '.join(item.parent_columns)}, but one row of {item.parent_table} is identified by "
        f"{' or by '.join(', '.join(sorted(key)) for key in keys[item.parent_table])}. Join on "
        f"all of those columns; add the missing ones to {item.child_table} and list them in its "
        "dimension_keys"
        for item in design.relationships
        if item.parent_table in keys
        and not any(key == set(item.parent_columns) for key in keys[item.parent_table])
    ]
    catalog = _declared_columns(design)
    facts = {metric.name: metric.fact_table for metric in design.metrics}
    needed = [
        (f"Metric {metric.name}", metric.fact_table, column.name)
        for metric in design.metrics
        for column in sqlglot.parse_one(metric.expression, read="duckdb").find_all(exp.Column)
        if column.find_ancestor(exp.Subquery) is None
    ]
    needed += [
        (f"Card {card.key}", facts[card.metric], name.rpartition(".")[2])
        for card in design.dashboard.cards
        for name in card.dimension_names()
    ]
    for label, fact, column in needed:
        try:
            _Star(design, fact, catalog).column(column)
        except CardError:
            problems.append(
                f"{label} needs {column}, which {fact} neither lists nor reaches. List it in the "
                "measures or dimension_keys of that fact if it belongs there, declare the missing "
                "many-to-one relationship, or use a metric of a fact that reaches it"
            )
    return list(dict.fromkeys(problems))


def fan_out_sql(design: DataDesign, card: CardSpec, catalog: Catalog, *, schema: str) -> str:
    """Return a query that is true when the card's joins keep one row per fact row."""
    metrics = card_metrics(design, card)
    star = _Star(design, metrics[0].fact_table, catalog)
    for metric in metrics:
        star.metric(metric.expression, schema)
    for name in card.dimension_names():
        star.sort_key(star.column(name))
    fact = _table(star.fact, schema)
    joined = star.joins(exp.select("count(*)").from_(fact), schema)
    single = exp.select("count(*)").from_(fact)
    return f"SELECT ({joined.sql(dialect='duckdb')}) = ({single.sql(dialect='duckdb')})"


def _label(name: str) -> str:
    return name.rpartition(".")[2].replace("_", " ").capitalize()


def _range_colors(column: str) -> list[dict[str, Any]]:
    return [
        {
            "columns": [column],
            "type": "range",
            "colors": HEATMAP_COLORS,
            "min_type": "all",
            "max_type": "all",
        }
    ]


def _visual_settings(query: CardQuery) -> dict[str, Any]:
    if query.dimension is None:
        return {}
    if query.kind == "heatmap":
        return {
            "table.pivot": True,
            "table.pivot_column": query.second_dimension,
            "table.cell_column": query.metric,
            "table.column_formatting": _range_colors(query.metric),
        }
    if query.kind == "table":
        return {"table.column_formatting": _range_colors(query.metric)}
    dimensions = [name for name in (query.dimension, query.second_dimension) if name]
    metrics = [name for name in (query.metric, query.second_metric) if name]
    if query.kind == "scatter":
        dimensions, metrics = [metrics[0], query.dimension], metrics[1:]
    settings: dict[str, Any] = {
        "graph.dimensions": dimensions,
        "graph.metrics": metrics,
        "graph.x_axis.title_text": _label(dimensions[0]),
    }
    if query.kind != "combo":
        settings["graph.y_axis.title_text"] = _label(metrics[0])
    if len(metrics) > 1:
        settings["series_settings"] = {name: {"title": _label(name)} for name in metrics}
    if query.kind == "bar":
        settings["graph.y_axis.auto_split"] = False
    if query.kind == "combo":
        settings["series_settings"][metrics[0]] |= {"display": "bar", "axis": "left"}
        settings["series_settings"][metrics[1]] |= {"display": "line", "axis": "right"}
    return settings


def metabase_payload(query: CardQuery, database_id: int) -> dict[str, Any]:
    columns = [
        query.dimension,
        query.second_dimension,
        query.metric,
        query.second_metric,
        *query.other_metrics,
    ]
    formats = {
        json.dumps(["name", name], separators=(",", ":")): {
            "column_title": _label(name),
            **({"number_style": "percent", "decimals": 1} if name in query.percent else {}),
        }
        for name in columns
        if name
    }
    return {
        "name": query.title,
        "display": query.display,
        "visualization_settings": {**_visual_settings(query), "column_settings": formats},
        "dataset_query": {
            "type": "native",
            "database": database_id,
            "native": {
                "query": query.sql,
                "template-tags": {
                    name: {"id": name, "name": name, "display-name": _label(name), "type": "text"}
                    for name in query.filters
                },
            },
        },
    }

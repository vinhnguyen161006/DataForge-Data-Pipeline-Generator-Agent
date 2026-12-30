"""Deterministic card SQL, shared by the sandbox check, the publisher and the export bundle."""

from collections import deque
from typing import Any

import sqlglot
from pydantic import BaseModel
from sqlglot import exp

from app.agents.schemas import CardSpec, DataDesign, RelationshipDefinition

Catalog = dict[str, dict[str, str]]
CARD_DISPLAY = {"kpi": "scalar", "line": "line", "bar": "bar"}


class CardError(ValueError):
    """The approved design cannot be answered from the mart that was built."""


class CardQuery(BaseModel):
    key: str
    title: str
    display: str
    metric: str
    dimension: str | None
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


def card_query(
    design: DataDesign,
    card: CardSpec,
    catalog: Catalog,
    *,
    schema: str,
    dialect: str,
    with_filters: bool,
) -> CardQuery:
    """Render one KPI, line or bar query over the mart.

    With filters, each dashboard filter that the fact can reach becomes an optional
    Metabase clause; without them the same query runs as plain SQL.
    """
    metric = next(item for item in design.metrics if item.name == card.metric)
    star = _Star(design, metric.fact_table, catalog)
    value = star.metric(metric.expression, schema)
    dimension = star.column(card.dimension) if card.type != "kpi" and card.dimension else None
    filters: dict[str, exp.Column] = {}
    for name in design.dashboard.filters if with_filters else []:
        try:
            filters[name.rpartition(".")[2]] = star.column(name)
        except CardError:
            continue
    query = exp.select()
    if dimension is not None:
        query = query.select(exp.alias_(dimension.copy(), card.dimension, quoted=True))
    query = query.select(exp.alias_(value, metric.name, quoted=True))
    query = star.joins(query.from_(_table(star.fact, schema)), schema)
    sql = query.sql(dialect=dialect, pretty=True)
    if filters:
        clauses = "\n".join(
            f"[[AND CAST({column.sql(dialect=dialect)} AS TEXT) = {{{{{name}}}}}]]"
            for name, column in filters.items()
        )
        sql += f"\nWHERE 1 = 1\n{clauses}"
    if dimension is not None:
        sql += f"\nGROUP BY 1\nORDER BY {'2 DESC' if card.type == 'bar' else '1'}"
    return CardQuery(
        key=card.key,
        title=card.title,
        display=CARD_DISPLAY[card.type],
        metric=metric.name,
        dimension=card.dimension if dimension is not None else None,
        sql=sql,
        filters=list(filters),
    )


def fan_out_sql(design: DataDesign, card: CardSpec, catalog: Catalog, *, schema: str) -> str:
    """Return a query that is true when the card's joins keep one row per fact row."""
    metric = next(item for item in design.metrics if item.name == card.metric)
    star = _Star(design, metric.fact_table, catalog)
    star.metric(metric.expression, schema)
    if card.type != "kpi" and card.dimension:
        star.column(card.dimension)
    fact = _table(star.fact, schema)
    joined = star.joins(exp.select("count(*)").from_(fact), schema)
    single = exp.select("count(*)").from_(fact)
    return f"SELECT ({joined.sql(dialect='duckdb')}) = ({single.sql(dialect='duckdb')})"


def metabase_payload(query: CardQuery, database_id: int) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    if query.dimension is not None:
        settings = {"graph.dimensions": [query.dimension], "graph.metrics": [query.metric]}
    return {
        "name": query.title,
        "display": query.display,
        "visualization_settings": settings,
        "dataset_query": {
            "type": "native",
            "database": database_id,
            "native": {
                "query": query.sql,
                "template-tags": {
                    name: {"id": name, "name": name, "display-name": name, "type": "text"}
                    for name in query.filters
                },
            },
        },
    }

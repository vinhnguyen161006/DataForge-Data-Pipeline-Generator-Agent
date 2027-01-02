from collections.abc import Callable

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.eliminate_ctes import eliminate_ctes
from sqlglot.optimizer.eliminate_joins import eliminate_joins
from sqlglot.optimizer.merge_subqueries import merge_subqueries
from sqlglot.optimizer.pushdown_predicates import pushdown_predicates
from sqlglot.optimizer.pushdown_projections import pushdown_projections
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.unnest_subqueries import unnest_subqueries

from app.codegen.refs import REF_SCHEMA

Catalog = dict[str, dict[str, str]]
Rule = Callable[[exp.Expr], exp.Expr]

RULES: tuple[tuple[str, Rule], ...] = (
    ("pushdown_predicates", lambda tree: pushdown_predicates(tree, dialect="duckdb")),
    ("pushdown_projections", lambda tree: pushdown_projections(tree)),
    ("merge_subqueries", lambda tree: eliminate_ctes(merge_subqueries(tree))),
    ("unnest_subqueries", unnest_subqueries),
    ("eliminate_joins", eliminate_joins),
)


def parse(sql: str) -> exp.Expr:
    return sqlglot.parse_one(sql, read="duckdb")


def normalize(sql: str) -> str:
    """Pretty-print SQL in the duckdb dialect so equal candidates can be deduplicated."""
    return parse(sql).sql(dialect="duckdb", pretty=True)


def rule_based_candidates(sql: str, catalog: Catalog | None = None) -> list[tuple[str, str]]:
    """Return distinct (rule name, candidate SQL) pairs; a rule that cannot apply is skipped.

    Candidates go through the same judge as LLM proposals, so a rule is never trusted
    to preserve results.
    """
    try:
        qualified = qualify(
            parse(sql), dialect="duckdb", schema={REF_SCHEMA: catalog} if catalog else None
        )
    except SqlglotError:
        return []
    seen = {normalize(sql), qualified.sql(dialect="duckdb", pretty=True)}
    candidates = []
    for name, rule in RULES:
        try:
            candidate = rule(qualified.copy()).sql(dialect="duckdb", pretty=True)
        except (SqlglotError, KeyError, ValueError, AttributeError):
            continue
        if candidate not in seen:
            seen.add(candidate)
            candidates.append((name, candidate))
    return candidates

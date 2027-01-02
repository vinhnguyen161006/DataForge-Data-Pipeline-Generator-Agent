"""Dashboard cards and pages: validation, SQL over a real mart, Metabase settings and layout."""

from datetime import date
from typing import Any

import duckdb
import pytest

from app.agents.schemas import (
    Band,
    CardSpec,
    DashboardPage,
    DataDesign,
    DimensionTable,
    MetricDefinition,
    validate_design,
)
from app.codegen.bands import band_models
from app.metabase.cards import card_query, fan_out_sql, join_problems, metabase_payload
from app.metabase.layout import GRID_WIDTH, dashboard_body
from app.metabase.pages import dashboard_pages
from tests.sales import sales_design

CATALOG = {
    "fct_orders": {
        "order_id": "INTEGER",
        "customer_id": "VARCHAR",
        "order_date": "DATE",
        "amount": "DOUBLE",
    },
    "dim_customer": {"customer_id": "VARCHAR", "city": "VARCHAR"},
}
MART = """
CREATE SCHEMA mart;
CREATE TABLE mart.dim_customer AS SELECT * FROM
  (VALUES ('1', 'Hue'), ('2', 'Hanoi')) t(customer_id, city);
CREATE TABLE mart.fct_orders AS SELECT * FROM (VALUES
  (1, '1', DATE '2026-01-01', 10.0), (2, '1', DATE '2026-01-01', 20.0),
  (3, '2', DATE '2026-01-01', 5.0), (4, '2', DATE '2026-02-01', 7.0)
) t(order_id, customer_id, order_date, amount);
"""
COMBO = CardSpec(
    key="orders_and_average",
    title="Orders and average amount",
    type="combo",
    metric="order_count",
    second_metric="average_amount",
    dimension="order_date",
)
HEATMAP = CardSpec(
    key="revenue_matrix",
    title="Revenue by month and city",
    type="heatmap",
    metric="revenue",
    dimension="order_date",
    second_dimension="city",
)


@pytest.fixture
def design() -> DataDesign:
    design = sales_design()
    design.metrics += [
        MetricDefinition(
            name=name,
            definition=name,
            expression=expression,
            fact_table="fct_orders",
            rationale="Requested by the user.",
        )
        for name, expression in (("order_count", "count(*)"), ("average_amount", "avg(amount)"))
    ]
    design.dashboard.metrics = [metric.name for metric in design.metrics]
    design.dashboard.cards += [COMBO, HEATMAP]
    design.facts[0].dimension_keys.append("order_date")
    return design


@pytest.mark.parametrize(
    ("card", "rows"),
    [
        (COMBO, [(date(2026, 1, 1), 3, 35 / 3), (date(2026, 2, 1), 1, 7.0)]),
        (
            HEATMAP,
            [
                (date(2026, 1, 1), "Hanoi", 5.0),
                (date(2026, 1, 1), "Hue", 30.0),
                (date(2026, 2, 1), "Hanoi", 7.0),
            ],
        ),
    ],
    ids=["combo", "heatmap"],
)
def test_cards_return_ordered_groups_without_fan_out(
    design: DataDesign, card: CardSpec, rows: list[tuple[Any, ...]]
) -> None:
    assert validate_design(design) == []
    assert join_problems(design) == []
    query = card_query(design, card, CATALOG, schema="mart", dialect="duckdb", with_filters=False)
    with duckdb.connect() as connection:
        connection.execute(MART)
        assert connection.execute(query.sql).fetchall() == rows
        fan_out = fan_out_sql(design, card, CATALOG, schema="mart")
        assert connection.execute(fan_out).fetchone() == (True,)


def test_metabase_draws_bars_with_a_line_and_a_coloured_pivot(design: DataDesign) -> None:
    combo, heatmap = (
        metabase_payload(
            card_query(design, card, CATALOG, schema="mart", dialect="postgres", with_filters=True),
            1,
        )
        for card in (COMBO, HEATMAP)
    )
    settings = combo["visualization_settings"]
    assert combo["display"] == "combo"
    assert settings["graph.metrics"] == ["order_count", "average_amount"]
    assert settings["series_settings"]["order_count"] == {
        "title": "Order count",
        "display": "bar",
        "axis": "left",
    }
    assert settings["series_settings"]["average_amount"] == {
        "title": "Average amount",
        "display": "line",
        "axis": "right",
    }

    settings = heatmap["visualization_settings"]
    assert heatmap["display"] == "table"
    assert settings["table.pivot_column"] == "city"
    assert settings["table.cell_column"] == "revenue"
    assert settings["table.column_formatting"][0]["columns"] == ["revenue"]


@pytest.mark.parametrize(
    ("card", "change", "problem"),
    [
        (COMBO, {"second_metric": None}, "requires a second_metric"),
        (COMBO, {"second_metric": "order_count"}, "requires a second_metric"),
        (COMBO, {"second_metric": "missing"}, "unknown dashboard metric"),
        (COMBO, {"dimension": None}, "declared dashboard dimension"),
        (HEATMAP, {"second_dimension": None}, "requires a second_dimension"),
        (HEATMAP, {"second_dimension": "order_date"}, "requires a second_dimension"),
        (HEATMAP, {"second_dimension": "region"}, "declared dashboard dimension"),
    ],
)
def test_incomplete_cards_cannot_be_approved(
    design: DataDesign, card: CardSpec, change: dict[str, str | None], problem: str
) -> None:
    design.dashboard.cards = [card.model_copy(update=change)]
    assert any(problem in item for item in validate_design(design))


def test_combo_metrics_must_share_one_fact(design: DataDesign) -> None:
    design.facts.append(design.facts[0].model_copy(update={"name": "fct_returns"}))
    design.metrics[-1].fact_table = "fct_returns"
    assert any("same fact table" in item for item in validate_design(design))


def test_heatmap_with_an_unreachable_column_dimension_is_reported(design: DataDesign) -> None:
    design.relationships = []
    problems = join_problems(design)
    assert any(item.startswith("Card revenue_matrix needs city") for item in problems)


@pytest.fixture
def banded(design: DataDesign) -> DataDesign:
    """Orders grouped by size; no order is large, and one amount is missing."""
    design.dimensions.append(
        DimensionTable(
            name="dim_size",
            business_key=["size"],
            source_table="orders",
            attributes=["sort_order"],
            bands=[
                Band(label="Small", condition="amount < 6"),
                Band(label="Medium", condition="amount < 50"),
                Band(label="Large", condition="amount >= 50"),
            ],
            rationale="Order size.",
        )
    )
    link = design.relationships[0].model_copy(
        update={
            "child_columns": ["size"],
            "parent_table": "dim_size",
            "parent_columns": ["size"],
        }
    )
    design.relationships.append(link)
    design.facts[0].dimension_keys.append("size")
    design.dashboard.dimensions.append("size")
    return design


def rows_of(design: DataDesign, card: CardSpec) -> list[tuple[Any, ...]]:
    catalog = {
        **CATALOG,
        "fct_orders": {**CATALOG["fct_orders"], "size": "VARCHAR"},
        "dim_size": {"size": "VARCHAR", "sort_order": "INTEGER"},
    }
    band = band_models(design)["models/mart/dim_size.sql"].split("\n", 1)[1]
    query = card_query(design, card, catalog, schema="mart", dialect="duckdb", with_filters=False)
    expression = design.dimensions[-1].band_expression
    with duckdb.connect() as connection:
        connection.execute(MART)
        connection.execute("INSERT INTO mart.fct_orders VALUES (5, '9', DATE '2026-02-01', NULL)")
        connection.execute(f"CREATE TABLE mart.dim_size AS {band}")
        connection.execute("ALTER TABLE mart.fct_orders ADD COLUMN size VARCHAR")
        connection.execute(f"UPDATE mart.fct_orders SET size = {expression}")
        fan_out = fan_out_sql(design, card, catalog, schema="mart")
        assert connection.execute(fan_out).fetchone() == (True,)
        return connection.execute(query.sql).fetchall()


def test_bands_keep_their_order_and_other_categories_are_ranked(banded: DataDesign) -> None:
    assert validate_design(banded) == []
    assert join_problems(banded) == []
    bar = COMBO.model_copy(update={"type": "bar", "second_metric": None, "dimension": "size"})
    assert rows_of(banded, bar) == [("Small", 1), ("Medium", 3), ("Unknown", 1)]
    city = bar.model_copy(update={"metric": "revenue", "dimension": "city"})
    assert rows_of(banded, city) == [("Hue", 30.0), ("Hanoi", 12.0), (None, None)]


def test_a_table_ranks_groups_with_every_metric_of_the_fact(banded: DataDesign) -> None:
    banded.metrics[-1].format = "percent"
    table = HEATMAP.model_copy(update={"type": "table", "dimension": "city"})
    assert rows_of(banded, table)[0] == ("Hue", 30.0, 2, 15.0)
    query = card_query(banded, table, CATALOG, schema="mart", dialect="duckdb", with_filters=False)
    assert query.other_metrics == ["order_count", "average_amount"]
    formats = metabase_payload(query, 1)["visualization_settings"]["column_settings"]
    assert formats['["name","average_amount"]']["number_style"] == "percent"
    assert "number_style" not in formats['["name","revenue"]']


def test_scatter_puts_its_metrics_on_the_axes(design: DataDesign) -> None:
    card = COMBO.model_copy(update={"type": "scatter", "dimension": "city"})
    query = card_query(design, card, CATALOG, schema="mart", dialect="duckdb", with_filters=False)
    settings = metabase_payload(query, 1)["visualization_settings"]
    assert settings["graph.dimensions"] == ["order_count", "city"]
    assert settings["graph.metrics"] == ["average_amount"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"bands": [Band(label="Small", condition="amount <")]}, "valid SQL condition for Small"),
        ({"bands": [Band(label="Small", condition="amount < 6")] * 2}, "duplicate labels"),
        ({"business_key": ["size", "city"]}, "one business key"),
    ],
)
def test_a_band_needs_one_condition_per_label(
    banded: DataDesign, change: dict[str, Any], problem: str
) -> None:
    banded.dimensions[-1] = banded.dimensions[-1].model_copy(update=change)
    assert any(problem in item for item in validate_design(banded))


def card_of(kind: str, page: str | None, second: str | None = None) -> dict[str, Any]:
    return {"kind": kind, "page": page, "second_dimension": second, "filters": []}


def test_layout_puts_kpis_first_and_wide_cards_last() -> None:
    cards = [card_of("table", None), *(card_of(kind, None) for kind in ("kpi", "combo", "bar"))]
    body = dashboard_body(cards, [1, 2, 3, 4], [], tab_ids={}, dashcard_ids={3: 70})
    placed = {item["card_id"]: item for item in body["dashcards"]}
    assert list(placed) == [2, 3, 4, 1]
    assert placed[1]["size_x"] == placed[2]["size_x"] == GRID_WIDTH
    assert placed[1]["row"] == placed[4]["row"] + placed[4]["size_y"]
    assert placed[3]["id"] == 70
    assert body["tabs"] == []


def test_every_page_is_a_tab_and_definitions_close_the_dashboard(design: DataDesign) -> None:
    design.dashboard.pages = [
        DashboardPage(title="Overview", question="How much is sold?"),
        DashboardPage(title="Cities", question="Which city buys most?"),
    ]
    assert any("requires a page" in item for item in validate_design(design))
    for card in design.dashboard.cards:
        card.page = "Overview"
    design.dashboard.cards[-1].page = "Cities"
    design.assumptions = ["Amounts | in one currency"]
    assert validate_design(design) == []

    pages = dashboard_pages(design)
    cards = [
        card_of(card.type, card.page, card.second_dimension) for card in design.dashboard.cards
    ]
    ids = list(range(1, len(cards) + 1))
    body = dashboard_body(cards, ids, pages, tab_ids={"Cities": 9}, dashcard_ids={})
    assert [tab["name"] for tab in body["tabs"]] == ["Overview", "Cities", "Definitions"]
    tabs = {item["card_id"]: item["dashboard_tab_id"] for item in body["dashcards"]}
    assert tabs[ids[-1]] == 9
    assert tabs[1] == body["tabs"][0]["id"] < 0
    texts = [
        item["visualization_settings"]["text"]
        for item in body["dashcards"]
        if item["card_id"] is None
    ]
    assert texts[:2] == ["How much is sold?", "Which city buys most?"]
    assert any("Order amount before refunds" in text for text in texts)
    assert any("Amounts \\| in one currency" in text for text in texts)

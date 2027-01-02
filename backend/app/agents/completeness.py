"""Plain-code comparison of a proposed design with what the profiled data could support."""

import math
import re

from app.agents.schemas import DataDesign, FactTable, StarDesign
from app.profiler.schemas import ColumnProfile, DataProfile

MAX_BAR_VALUES = 30
MAX_HEATMAP_COLUMNS = 12
MAX_SERIES = 6
MAX_LINE_POINTS = 120
MIN_BAND_VALUES = 10
TARGET_DIMENSIONS = 8
TARGET_BANDS = 3
TARGET_METRICS = 12
METRICS_PER_NUMBER = 3
TARGET_PAGES = 4
PAGE_KPIS = 3
PAGE_CHARTS = 4
DATE_TYPES = ("DATE", "TIMESTAMP")
LABEL_TYPES = ("VARCHAR", "BOOLEAN")
NUMBER_TYPES = ("DOUBLE", "FLOAT", "DECIMAL", "BIGINT", "INTEGER")
IDENTIFIER = re.compile(r"(id|key|code|number|no)$", re.IGNORECASE)


def unknown_sources(design: StarDesign, profile: DataProfile) -> list[str]:
    """List source tables the profile does not have, such as a file name used as a table name."""
    tables = {table.name for table in profile.tables}
    named = {source for fact in design.facts for source in fact.source_tables} | {
        dimension.source_table for dimension in design.dimensions
    }
    if not tables or named <= tables:
        return []
    return [
        f"Unknown source tables {', '.join(sorted(named - tables))}; "
        f"the profile has {', '.join(sorted(tables))}"
    ]


def _row_limit(design: StarDesign, fact: FactTable, profile: DataProfile) -> float:
    """Return the most rows the fact key can tell apart, or infinity when it is unknown."""
    distinct: dict[str, int] = {}
    for table in profile.tables:
        if table.name in fact.source_tables:
            for column in table.columns:
                distinct[column.name] = max(distinct.get(column.name, 0), column.distinct_count)
    limits = [
        math.prod(distinct[column] for column in key.columns)
        for key in design.keys
        if key.table == fact.name and all(column in distinct for column in key.columns)
    ]
    return min(limits, default=math.inf)


def _lost_detail(design: StarDesign, profile: DataProfile) -> list[str]:
    gaps = []
    limits = {fact.name: _row_limit(design, fact, profile) for fact in design.facts}
    for table in profile.tables:
        facts = [fact.name for fact in design.facts if table.name in fact.source_tables]
        if facts and all(limits[name] < table.row_count for name in facts):
            gaps.append(
                f"{table.name} has {table.row_count} rows, but {', '.join(facts)} only keeps an "
                "aggregate of it. Add a fact at the grain of that table."
            )
    return gaps


def _columns(profile: DataProfile) -> list[ColumnProfile]:
    return [column for table in profile.tables for column in table.columns]


def _labels(profile: DataProfile) -> set[str]:
    return {
        column.name
        for column in _columns(profile)
        if column.inferred_type.startswith(LABEL_TYPES)
        and 1 < column.distinct_count <= MAX_BAR_VALUES
    }


def star_gaps(design: StarDesign, profile: DataProfile) -> list[str]:
    """List where the star is thinner than the data; an empty list means nothing to add."""
    if not profile.tables:
        return []
    gaps = _lost_detail(design, profile)
    used = {source for fact in design.facts for source in fact.source_tables} | {
        word
        for dimension in design.dimensions
        for word in [dimension.source_table, *re.findall(r"\w+", dimension.rationale)]
    }
    if unused := [table.name for table in profile.tables if table.name not in used]:
        gaps.append(f"Source tables not used at all: {', '.join(unused)}.")

    labels = _labels(profile)
    numbers = {
        column.name
        for column in _columns(profile)
        if column.distinct_count > MIN_BAND_VALUES
        and column.inferred_type.startswith(NUMBER_TYPES)
        and not IDENTIFIER.search(column.name)
    }
    bands = [dimension for dimension in design.dimensions if dimension.members]
    wanted_dimensions = min(TARGET_DIMENSIONS, len(labels) + len(numbers))
    if len(design.dimensions) < wanted_dimensions:
        gaps.append(
            f"{len(design.dimensions)} dimensions; the data supports at least "
            f"{wanted_dimensions}. Add category and band dimensions."
        )
    wanted_bands = min(TARGET_BANDS, len(numbers))
    if len(bands) < wanted_bands:
        gaps.append(
            f"{len(bands)} dimensions with bands; aim for at least {wanted_bands}. "
            f"Numbers to group: {', '.join(sorted(numbers))}."
        )
    linked = {item.parent_table for item in design.relationships}
    if loose := [item.name for item in design.dimensions if item.name not in linked]:
        gaps.append(
            f"Dimensions that no fact reaches: {', '.join(loose)}. List their key in the "
            "dimension_keys of a fact and declare the relationship."
        )
    wanted_metrics = min(TARGET_METRICS, METRICS_PER_NUMBER * (len(numbers) + 1))
    if len(design.metrics) < wanted_metrics:
        gaps.append(f"{len(design.metrics)} metrics; aim for at least {wanted_metrics}.")
    if labels and not any(metric.format == "percent" for metric in design.metrics):
        gaps.append("No rate or share with the format percent.")
    return gaps


def _page_gaps(design: DataDesign, groups: int) -> list[str]:
    """Compare each page with what the metrics and the columns to group by allow."""
    wanted_kpis = min(PAGE_KPIS, len(design.metrics))
    wanted_charts = min(PAGE_CHARTS, groups)
    gaps = []
    for page in design.dashboard.pages:
        cards = [card for card in design.dashboard.cards if card.page == page.title]
        kpis = sum(card.type == "kpi" for card in cards)
        if kpis < wanted_kpis or len(cards) - kpis < wanted_charts:
            gaps.append(
                f"Page {page.title} has {kpis} KPI cards and {len(cards) - kpis} charts; the "
                f"data supports about {wanted_kpis} and {wanted_charts}."
            )
    return gaps


def _missing_forms(design: DataDesign) -> list[str]:
    cards = design.dashboard.cards
    facts = [metric.fact_table for metric in design.metrics]
    missing = []
    if len(facts) > len(set(facts)):
        if not any(card.type == "combo" for card in cards):
            missing.append("combo of a volume and its rate")
        if not any(card.type == "table" for card in cards):
            missing.append("table that ranks groups")
        if len(design.dimensions) > 1 and not any(card.type == "scatter" for card in cards):
            missing.append("scatter of share against rate")
    if len(design.dimensions) > 1:
        if not any(card.type == "heatmap" for card in cards):
            missing.append("heatmap of two drivers")
        if not any(
            card.type in {"bar", "line"} and len(card.dimension_names()) > 1 for card in cards
        ):
            missing.append("bar or line with a second_dimension")
    return [f"No {form}." for form in missing]


def _unreadable(design: DataDesign, profile: DataProfile) -> list[str]:
    """List charts with more points, bars or series than a reader can tell apart."""
    gaps = []
    cards = design.dashboard.cards
    sizes: dict[str, int] = {}
    for column in _columns(profile):
        sizes[column.name] = max(sizes.get(column.name, 0), column.distinct_count)
    dates = {
        column.name for column in _columns(profile) if column.inferred_type.startswith(DATE_TYPES)
    }

    def over(limit: int, names: list[str | None]) -> list[str]:
        return sorted({name for name in names if name and sizes.get(name, 0) > limit})

    timed = [card.dimension for card in cards if card.type in {"line", "combo"}]
    if raw := [name for name in over(MAX_LINE_POINTS, timed) if name in dates]:
        gaps.append(
            f"Line or combo cards on daily dates: {', '.join(raw)}. Use derived month columns."
        )
    grouped = [card.dimension for card in cards if card.type in {"bar", "heatmap", "scatter"}]
    grouped += [name for name in timed if name not in dates]
    if raw := over(MAX_BAR_VALUES, grouped):
        gaps.append(
            f"Charts on columns with more than {MAX_BAR_VALUES} values: {', '.join(raw)}. "
            "Use a category or a band."
        )
    for types, limit in ((("heatmap",), MAX_HEATMAP_COLUMNS), (("bar", "line"), MAX_SERIES)):
        second = [card.second_dimension for card in cards if card.type in types]
        if raw := over(limit, second):
            gaps.append(
                f"{' or '.join(types).capitalize()} cards with more than {limit} values in "
                f"second_dimension: {', '.join(raw)}. Swap the dimensions, or use a column with "
                "fewer values."
            )
    shares = {metric.name for metric in design.metrics if " over " in metric.expression.lower()}
    if raw := sorted({card.metric for card in cards if card.type == "kpi"} & shares):
        gaps.append(f"KPI cards that always show 100%: {', '.join(raw)}. Use another metric.")
    return gaps


def dashboard_gaps(design: DataDesign, profile: DataProfile) -> list[str]:
    """List where the dashboard is thinner than the star and the data allow."""
    if not profile.tables:
        return []
    board = design.dashboard
    labels = _labels(profile)
    has_dates = any(column.inferred_type.startswith(DATE_TYPES) for column in _columns(profile))
    charts = [card for card in board.cards if card.type != "kpi"]
    wanted_pages = min(TARGET_PAGES, 1 + max(len(labels), len(design.dimensions)) // 3)
    gaps = []
    if wanted_pages > 1 and len(board.pages) < wanted_pages:
        gaps.append(f"{len(board.pages)} pages; the data supports at least {wanted_pages}.")
    wanted_charts = len(labels) + has_dates if wanted_pages == 1 else PAGE_CHARTS * wanted_pages
    if len(charts) < wanted_charts:
        gaps.append(f"{len(charts)} charts; the data supports at least {wanted_charts}.")
    gaps += _page_gaps(design, max(len(labels), len(design.dimensions)) + has_dates)
    if has_dates and not any(card.type == "line" for card in board.cards):
        gaps.append("No line card, although the sources contain dates.")
    gaps += _missing_forms(design)
    gaps += _unreadable(design, profile)
    shown = {
        name.rpartition(".")[2]
        for name in [*board.filters, *(name for card in charts for name in card.dimension_names())]
    }
    if hidden := [
        dimension.name
        for dimension in design.dimensions
        if not shown & {*dimension.attributes, *dimension.business_key}
    ]:
        gaps.append(f"Dimensions without any chart or filter: {', '.join(hidden)}.")
    return gaps

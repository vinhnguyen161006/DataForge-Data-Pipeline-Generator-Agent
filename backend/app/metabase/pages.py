"""Dashboard pages of a design, closed by a page that defines its figures."""

from typing import Any

from app.agents.schemas import DataDesign

DEFINITIONS_TITLE = "Definitions"
DEFINITIONS_QUESTION = "What does each figure mean, and how far can it be trusted?"


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = [header, ["---"] * len(header), *([_cell(cell) for cell in row] for row in rows)]
    return "\n".join(f"| {' | '.join(line)} |" for line in lines)


def _definitions(design: DataDesign) -> list[str]:
    metrics = [
        [metric.name.replace("_", " ").capitalize(), metric.definition, metric.fact_table]
        for metric in design.metrics
    ]
    tables = [[fact.name, fact.grain] for fact in design.facts]
    limits = [f"- {_cell(item)}" for item in design.assumptions]
    limits += [
        f"- Rows of {rule.table} where {_cell(rule.condition)}: {rule.action.replace('_', ' ')}"
        for rule in design.cleaning_rules
    ]
    notes = [
        "## Metrics\n\n" + _table(["Metric", "Definition", "Fact table"], metrics),
        "## What one row is\n\n" + _table(["Fact table", "One row"], tables),
    ]
    if limits:
        notes.append("## Assumptions and data rules\n\n" + "\n".join(limits))
    return notes


def dashboard_pages(design: DataDesign) -> list[dict[str, Any]]:
    """Return the pages in order; a design without pages stays a single sheet."""
    pages = [page.model_dump() for page in design.dashboard.pages]
    if not pages:
        return []
    titles = {page["title"] for page in pages}
    return [
        *pages,
        {
            "title": "About the data" if DEFINITIONS_TITLE in titles else DEFINITIONS_TITLE,
            "question": DEFINITIONS_QUESTION,
            "notes": _definitions(design),
        },
    ]

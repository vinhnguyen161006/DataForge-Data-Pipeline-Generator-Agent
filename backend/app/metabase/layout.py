"""Dashboard pages, layout and filters. Shared with the exported bundle."""

from typing import Any

GRID_WIDTH = 24
HEADING_HEIGHT = 1
KPI_HEIGHT = 3
CHART_HEIGHT = 7
KPIS_PER_ROW = 6
CHARTS_PER_ROW = 3
WIDE_PER_ROW = 2
NOTE_LINE_LENGTH = 110


def _parameters(filters: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "id": name,
            "name": name.replace("_", " ").capitalize(),
            "slug": name,
            "type": "category",
            "sectionId": "string",
        }
        for name in filters
    ]


def _rows(items: list[Any], most: int) -> list[list[Any]]:
    """Split items into the fewest rows of nearly equal length, longer rows first."""
    count = -(-len(items) // most)
    rows = []
    for index in range(count):
        size = -(-len(items) // (count - index))
        rows.append(items[:size])
        items = items[size:]
    return rows


def _note_height(text: str) -> int:
    lines = sum(1 + len(line) // NOTE_LINE_LENGTH for line in text.splitlines())
    return 1 + -(-(lines - 1) * 3 // 5)


def _text(kind: str, text: str) -> dict[str, Any]:
    return {
        "card_id": None,
        "parameter_mappings": [],
        "visualization_settings": {
            "virtual_card": {
                "name": None,
                "display": kind,
                "visualization_settings": {},
                "dataset_query": {},
                "archived": False,
            },
            "text": text,
        },
    }


def _card(card: dict[str, Any], card_id: int) -> dict[str, Any]:
    return {
        "card_id": card_id,
        "parameter_mappings": [
            {
                "parameter_id": name,
                "card_id": card_id,
                "target": ["variable", ["template-tag", name]],
            }
            for name in card["filters"]
        ],
    }


def _page_rows(
    cards: list[tuple[dict[str, Any], int]],
) -> list[tuple[int, list[dict[str, Any]]]]:
    """KPIs on top, then charts, then cards that need more width to stay readable."""
    groups: dict[str, list[dict[str, Any]]] = {"kpi": [], "chart": [], "wide": []}
    for card, card_id in cards:
        group = "kpi" if card["kind"] == "kpi" else "chart"
        if card["kind"] in {"table", "scatter"} or card["second_dimension"]:
            group = "wide"
        groups[group].append(_card(card, card_id))
    return [
        *((KPI_HEIGHT, row) for row in _rows(groups["kpi"], KPIS_PER_ROW)),
        *((CHART_HEIGHT, row) for row in _rows(groups["chart"], CHARTS_PER_ROW)),
        *((CHART_HEIGHT, row) for row in _rows(groups["wide"], WIDE_PER_ROW)),
    ]


def dashboard_body(
    cards: list[dict[str, Any]],
    card_ids: list[int],
    pages: list[dict[str, Any]],
    *,
    tab_ids: dict[str, int],
    dashcard_ids: dict[int, int],
) -> dict[str, Any]:
    """Lay out one tab per page, or a single sheet without pages.

    A page has a title, a question shown as its heading and optional Markdown notes.
    Every row fills the grid, because Metabase moves cards up into free space.
    Negative ids ask Metabase to create a tab or dashcard; known ids are updated in place.
    """
    placed: list[dict[str, Any]] = []
    numbered = list(zip(cards, card_ids, strict=True))
    tabs = [
        {"id": tab_ids.get(page["title"], -(index + 1)), "name": page["title"]}
        for index, page in enumerate(pages)
    ]
    sheets: list[tuple[int | None, list[tuple[int, list[dict[str, Any]]]]]] = []
    for page, tab in zip(pages, tabs, strict=True):
        sheets.append(
            (
                tab["id"],
                [
                    (HEADING_HEIGHT, [_text("heading", page["question"])]),
                    *_page_rows([item for item in numbered if item[0]["page"] == page["title"]]),
                    *(
                        (_note_height(note), [_text("text", note)])
                        for note in page.get("notes", [])
                    ),
                ],
            )
        )
    for tab_id, rows in sheets or [(None, _page_rows(numbered))]:
        top = 0
        for height, row in rows:
            width = GRID_WIDTH // len(row)
            for index, item in enumerate(row):
                placed.append(
                    {
                        **item,
                        "id": dashcard_ids.get(item["card_id"], -(len(placed) + 1)),
                        "dashboard_tab_id": tab_id,
                        "row": top,
                        "col": index * width,
                        "size_x": width,
                        "size_y": height,
                    }
                )
            top += height
    filters = list(dict.fromkeys(name for card in cards for name in card["filters"]))
    return {
        "parameters": _parameters(filters),
        "width": "full" if pages else "fixed",
        "tabs": tabs,
        "dashcards": placed,
    }

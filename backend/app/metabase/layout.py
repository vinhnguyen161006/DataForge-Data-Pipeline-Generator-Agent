"""Dashboard layout and filters. Shared with the exported bundle."""

from typing import Any

GRID_WIDTH = 24
KPI_SIZE = (6, 3)
CHART_SIZE = (12, 7)


def parameters(filters: list[str]) -> list[dict[str, Any]]:
    return [
        {"id": name, "name": name, "slug": name, "type": "category", "sectionId": "string"}
        for name in filters
    ]


def dashcards(
    cards: list[dict[str, Any]], card_ids: list[int], existing: dict[int, int]
) -> list[dict[str, Any]]:
    """Place KPIs first and charts below; negative ids ask Metabase to create a dashcard."""
    placed = []
    column = row = row_height = 0
    order = sorted(
        zip(cards, card_ids, strict=True), key=lambda pair: pair[0]["display"] != "scalar"
    )
    for index, (card, card_id) in enumerate(order):
        width, height = KPI_SIZE if card["display"] == "scalar" else CHART_SIZE
        if column + width > GRID_WIDTH or height != (row_height or height):
            column, row = 0, row + row_height
            row_height = 0
        row_height = height
        placed.append(
            {
                "id": existing.get(card_id, -(index + 1)),
                "card_id": card_id,
                "row": row,
                "col": column,
                "size_x": width,
                "size_y": height,
                "parameter_mappings": [
                    {
                        "parameter_id": name,
                        "card_id": card_id,
                        "target": ["variable", ["template-tag", name]],
                    }
                    for name in card["filters"]
                ],
            }
        )
        column += width
    return placed

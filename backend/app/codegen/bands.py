"""Dimension models of bands, written from the approved bands instead of by the model."""

from sqlglot import exp

from app.agents.schemas import DataDesign, DimensionTable


def _band_sql(dimension: DimensionTable) -> str:
    rows = ",\n    ".join(
        f"({exp.Literal.string(member).sql(dialect='duckdb')}, {position})"
        for position, member in enumerate(dimension.members, 1)
    )
    label = exp.to_identifier(dimension.business_key[0], quoted=True).sql(dialect="duckdb")
    return (
        "{{ config(materialized='table') }}\n\n"
        f"SELECT {label}, sort_order\nFROM (\n    VALUES\n    {rows}\n)"
        f" AS band ({label}, sort_order)\n"
    )


def band_models(design: DataDesign) -> dict[str, str]:
    """Return one model per band: its labels in order, closed by the unknown member."""
    return {
        f"models/mart/{dimension.name}.sql": _band_sql(dimension)
        for dimension in design.dimensions
        if dimension.members
    }

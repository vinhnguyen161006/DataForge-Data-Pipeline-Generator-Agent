from typing import Any

import yaml

from app.agents.schemas import CleaningRule, Constraint, DataDesign

LAYERS = ("silver", "mart")


def silver_model_name(table: str) -> str:
    return table if table.startswith("silver_") else f"silver_{table}"


def model_name(constraint: Constraint) -> str:
    return silver_model_name(constraint.model) if constraint.layer == "silver" else constraint.model


def _entry(name: str, severity: str | None, **arguments: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"arguments": arguments} if arguments else {}
    if severity is not None:
        body["config"] = {"severity": severity}
    return {name: body}


def constraint_tests(constraint: Constraint) -> list[dict[str, Any]]:
    """Map one approved constraint to model-level dataforge tests.

    Silver tests warn because silver quarantines bad rows; mart tests must pass.
    """
    severity = "warn" if constraint.layer == "silver" else None
    columns, params = constraint.columns, constraint.params
    match constraint.kind:
        case "not_null":
            return [_entry("dataforge_not_null", severity, columns=columns)]
        case "unique":
            return [_entry("dataforge_unique_combination", severity, columns=columns)]
        case "accepted_values":
            return [
                _entry(
                    "dataforge_accepted_values",
                    severity,
                    column=columns[0],
                    accepted=params["values"],
                )
            ]
        case "relationship":
            return [
                _entry(
                    "dataforge_relationship",
                    severity,
                    columns=columns,
                    to=f"ref('{params['to_model']}')",
                    to_columns=params["to_columns"],
                )
            ]
        case "expression":
            return [
                _entry("dataforge_expression_is_true", severity, expression=params["expression"])
            ]


def fail_rule_test(rule: CleaningRule) -> dict[str, Any]:
    """An approved fail_pipeline rule stops the build when any row violates it."""
    return _entry("dataforge_no_rows_match", None, condition=rule.condition)


def schema_yml(design: DataDesign) -> dict[str, str]:
    """Render schema files ONLY from constraints and fail rules approved at gate 1 (FR-08)."""
    layers: dict[str, dict[str, list[dict[str, Any]]]] = {layer: {} for layer in LAYERS}
    for constraint in design.constraints:
        tests = layers[constraint.layer].setdefault(model_name(constraint), [])
        tests += [test for test in constraint_tests(constraint) if test not in tests]
    marts = design.mart_tables()
    for rule in design.cleaning_rules:
        if rule.action == "fail_pipeline":
            mart = rule.table in marts
            name = rule.table if mart else silver_model_name(rule.table)
            tests = layers["mart" if mart else "silver"].setdefault(name, [])
            tests.append(fail_rule_test(rule))
    return {
        f"models/{layer}/_schema.yml": yaml.safe_dump(
            {
                "version": 2,
                "models": [
                    {"name": name, "data_tests": tests} for name, tests in sorted(models.items())
                ],
            },
            sort_keys=False,
        )
        for layer, models in layers.items()
        if models
    }

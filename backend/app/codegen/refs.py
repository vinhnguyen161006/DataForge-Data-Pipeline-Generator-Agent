"""Reversible mapping between the strict Jinja subset of generated models and plain SQL.

`{{ ref('model') }}` becomes the table `__ref__.model` and `{{ var('loaded_at') }}`
becomes `__var__loaded_at`, so sqlglot and DuckDB can work on a model and an accepted
rewrite can be written back as a dbt model.
"""

import re

REF_SCHEMA = "__ref__"
VAR_PREFIX = "__var__"
ALLOWED_VARS = ("loaded_at", "batch_id")
TABLE_CONFIG = "{{ config(materialized='table') }}"

_CONFIG = re.compile(r"\{\{\s*config\(\s*materialized\s*=\s*(['\"])table\1\s*\)\s*\}\}")
_REF = re.compile(r"\{\{\s*ref\(\s*(['\"])([A-Za-z_][A-Za-z0-9_]*)\1\s*\)\s*\}\}")
_VAR = re.compile(rf"\{{\{{\s*var\(\s*(['\"])({'|'.join(ALLOWED_VARS)})\1\s*\)\s*\}}\}}")
_REF_TOKEN = re.compile(rf'"?{REF_SCHEMA}"?\."?([A-Za-z_][A-Za-z0-9_]*)"?')
_VAR_TOKEN = re.compile(rf"{VAR_PREFIX}({'|'.join(ALLOWED_VARS)})")


def to_plain_sql(model_sql: str) -> str:
    """Replace allowed Jinja calls; any other Jinja is left in place for the guard to reject."""
    sql = _CONFIG.sub("", model_sql)
    sql = _REF.sub(lambda match: f"{REF_SCHEMA}.{match.group(2)}", sql)
    return _VAR.sub(lambda match: f"{VAR_PREFIX}{match.group(2)}", sql).strip()


def to_model_sql(plain_sql: str) -> str:
    """Write plain SQL back as a dbt model."""
    sql = _REF_TOKEN.sub(lambda match: f"{{{{ ref('{match.group(1)}') }}}}", plain_sql)
    sql = _VAR_TOKEN.sub(lambda match: f"{{{{ var('{match.group(1)}') }}}}", sql)
    return f"{TABLE_CONFIG}\n\n{sql.strip()}\n"


def bind(plain_sql: str, *, relations: dict[str, str], variables: dict[str, str]) -> str:
    """Point plain SQL at physical relations and variable values for execution."""
    sql = _REF_TOKEN.sub(lambda match: relations[match.group(1)], plain_sql)
    return _VAR_TOKEN.sub(lambda match: variables[match.group(1)], sql)

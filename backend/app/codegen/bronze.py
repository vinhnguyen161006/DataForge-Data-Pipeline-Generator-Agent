from app.ingest.sniff import CsvReadConfig
from app.profiler.profile import table_name_for

LINEAGE_COLUMNS = ("_batch_id", "_source_file", "_row_number", "_loaded_at")


def bronze_model_name(filename: str) -> str:
    """Match the table names the profiler shows to the Modeler and to Codegen."""
    return f"bronze_{table_name_for(filename)}"


def bronze_model_sql(filename: str, config: CsvReadConfig) -> str:
    """Render a bronze model that keeps every source value as text and adds lineage.

    The loader stages each raw file as UTF-8 under raw_dir, so only the encoding
    differs from the confirmed read configuration.
    """
    path = "{{ var('raw_dir') }}/" + filename
    utf8 = config.model_copy(update={"encoding": "utf-8"})
    source = utf8.duckdb_read_expr("__path__", all_varchar=True).replace("__path__", path)
    return f"""SELECT
    *,
    '{{{{ var("batch_id") }}}}' AS _batch_id,
    '{filename.replace("'", "''")}' AS _source_file,
    row_number() OVER () AS _row_number,
    CAST('{{{{ var("loaded_at") }}}}' AS TIMESTAMP) AS _loaded_at
FROM {source}
"""


def bronze_models(files: dict[str, CsvReadConfig]) -> dict[str, str]:
    """Return {models/bronze/bronze_<table>.sql: sql} for every source file."""
    return {
        f"models/bronze/{bronze_model_name(filename)}.sql": bronze_model_sql(filename, config)
        for filename, config in sorted(files.items())
    }

# Exported pipeline

CSV files, dbt on DuckDB, PostgreSQL, Metabase. Nothing here calls the platform that generated it.

## Rebuild the mart and the dashboard

You need Docker with the Compose plugin.

1. Copy `.env.example` to `.env` and fill in every empty value. Use letters and digits in
   `PUBLISHER_PASSWORD`, because it becomes part of a connection URL. Metabase refuses weak
   admin passwords.
2. Put the source files listed in `source_manifest.json` into `data/raw/`, with the same names.
3. Run:

   ```
   docker compose up -d --wait postgres metabase
   docker compose run --build --rm pipeline
   ```

The last line printed is the dashboard address. Running the pipeline again with the same files
replaces the mart and updates the same dashboard. If a test fails, nothing is published.

## Contents

| Path | Purpose |
|---|---|
| `project/` | The approved dbt project: models, `schema.yml` tests, macros, sample `profiles.yml` |
| `project/scripts/load_csv.py` | CSV loader; `project/read_configs.json` holds encodings and formats |
| `source_manifest.json` | Names, sizes and checksums of the files the version was tested with |
| `scripts/run_pipeline.py` | Runs `build`, `publish` and `dashboard`, or only the steps you name |
| `scripts/publish_to_postgres.py` | Loads a staging schema, compares it with DuckDB, then switches views |
| `scripts/build_dashboard.py`, `dashboard.json` | Dashboard configuration and rebuild script |
| `dags/dataforge_pipeline.py` | Airflow 3 DAG; set `PIPELINE_HOME` and `PIPELINE_PYTHON` |
| `manifest.json` | Approved version, its fingerprint and the checksum of every file |
| `verification_report.json` | Tests, timings and rewrite decisions the Reviewer approved |

## Your own changes

Changes you make here are an independent branch: they are not covered by the approval in
`manifest.json` and are not sent back to the platform.

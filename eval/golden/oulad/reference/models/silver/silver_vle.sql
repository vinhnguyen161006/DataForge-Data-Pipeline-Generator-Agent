{{ config(materialized='table') }}

SELECT
    CAST(id_site AS INTEGER) AS id_site,
    code_module,
    code_presentation,
    activity_type,
    CAST(NULLIF(week_from, '') AS INTEGER) AS week_from,
    CAST(NULLIF(week_to, '') AS INTEGER) AS week_to
FROM {{ ref('bronze_vle') }}

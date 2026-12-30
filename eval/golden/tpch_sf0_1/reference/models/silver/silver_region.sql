{{ config(materialized='table') }}

SELECT
    CAST(NULLIF(r_regionkey, '') AS INTEGER) AS r_regionkey,
    NULLIF(TRIM(r_name), '') AS r_name
FROM {{ ref('bronze_region') }}

{{ config(materialized='table') }}

SELECT
    CAST(NULLIF(n_nationkey, '') AS INTEGER) AS n_nationkey,
    NULLIF(TRIM(n_name), '') AS n_name,
    CAST(NULLIF(n_regionkey, '') AS INTEGER) AS n_regionkey
FROM {{ ref('bronze_nation') }}

{{ config(materialized='table') }}

SELECT
    CAST(NULLIF(c_custkey, '') AS INTEGER) AS c_custkey,
    NULLIF(TRIM(c_name), '') AS c_name,
    CAST(NULLIF(c_nationkey, '') AS INTEGER) AS c_nationkey,
    NULLIF(TRIM(c_mktsegment), '') AS c_mktsegment
FROM {{ ref('bronze_customer') }}

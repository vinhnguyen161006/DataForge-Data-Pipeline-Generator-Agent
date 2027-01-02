{{ config(materialized='table') }}

SELECT
    CAST(NULLIF(s_suppkey, '') AS INTEGER) AS s_suppkey,
    NULLIF(TRIM(s_name), '') AS s_name,
    CAST(NULLIF(s_nationkey, '') AS INTEGER) AS s_nationkey,
    CAST(NULLIF(s_acctbal, '') AS DECIMAL(15,2)) AS s_acctbal
FROM {{ ref('bronze_supplier') }}

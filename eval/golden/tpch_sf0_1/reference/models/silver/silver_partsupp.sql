{{ config(materialized='table') }}

SELECT
    CAST(NULLIF(ps_partkey, '') AS INTEGER) AS ps_partkey,
    CAST(NULLIF(ps_suppkey, '') AS INTEGER) AS ps_suppkey,
    CAST(NULLIF(ps_availqty, '') AS INTEGER) AS ps_availqty,
    CAST(NULLIF(ps_supplycost, '') AS DECIMAL(15,2)) AS ps_supplycost
FROM {{ ref('bronze_partsupp') }}

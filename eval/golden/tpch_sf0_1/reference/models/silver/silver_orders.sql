{{ config(materialized='table') }}

SELECT
    CAST(NULLIF(o_orderkey, '') AS INTEGER) AS o_orderkey,
    CAST(NULLIF(o_custkey, '') AS INTEGER) AS o_custkey,
    NULLIF(TRIM(o_orderstatus), '') AS o_orderstatus,
    CAST(NULLIF(o_totalprice, '') AS DECIMAL(15,2)) AS o_totalprice,
    CAST(NULLIF(o_orderdate, '') AS DATE) AS o_orderdate,
    NULLIF(TRIM(o_orderpriority), '') AS o_orderpriority
FROM {{ ref('bronze_orders') }}

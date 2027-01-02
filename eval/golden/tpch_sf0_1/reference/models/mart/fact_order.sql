{{ config(materialized='table') }}

SELECT
    o_orderkey,
    o_custkey,
    o_orderstatus,
    o_totalprice,
    o_orderdate,
    o_orderpriority
FROM {{ ref('silver_orders') }}

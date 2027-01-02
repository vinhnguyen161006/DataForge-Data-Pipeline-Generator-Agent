{{ config(materialized='table') }}

SELECT
    c_custkey,
    c_name,
    c_nationkey,
    c_mktsegment
FROM {{ ref('silver_customer') }}

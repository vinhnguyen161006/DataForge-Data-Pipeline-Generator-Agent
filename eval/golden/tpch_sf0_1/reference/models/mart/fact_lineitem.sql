{{ config(materialized='table') }}

SELECT
    l_orderkey,
    l_linenumber,
    l_partkey,
    l_suppkey,
    l_quantity,
    l_extendedprice,
    l_discount,
    l_tax
FROM {{ ref('silver_lineitem') }}

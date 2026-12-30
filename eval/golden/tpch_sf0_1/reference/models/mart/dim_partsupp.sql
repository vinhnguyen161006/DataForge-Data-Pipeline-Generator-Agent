{{ config(materialized='table') }}

SELECT
    ps_partkey,
    ps_suppkey,
    ps_availqty,
    ps_supplycost
FROM {{ ref('silver_partsupp') }}

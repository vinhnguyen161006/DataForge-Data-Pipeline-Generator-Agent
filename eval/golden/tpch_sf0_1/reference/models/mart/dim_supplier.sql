{{ config(materialized='table') }}

SELECT
    s_suppkey,
    s_name,
    s_nationkey,
    s_acctbal
FROM {{ ref('silver_supplier') }}

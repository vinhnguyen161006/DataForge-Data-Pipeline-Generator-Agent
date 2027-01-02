{{ config(materialized='table') }}

SELECT
    n_nationkey,
    n_name,
    n_regionkey
FROM {{ ref('silver_nation') }}

{{ config(materialized='table') }}

SELECT
    p_partkey,
    p_name,
    p_brand,
    p_type,
    p_size,
    p_retailprice
FROM {{ ref('silver_part') }}

{{ config(materialized='table') }}

SELECT
    CAST(NULLIF(p_partkey, '') AS INTEGER) AS p_partkey,
    NULLIF(TRIM(p_name), '') AS p_name,
    NULLIF(TRIM(p_brand), '') AS p_brand,
    NULLIF(TRIM(p_type), '') AS p_type,
    CAST(NULLIF(p_size, '') AS INTEGER) AS p_size,
    CAST(NULLIF(p_retailprice, '') AS DECIMAL(15,2)) AS p_retailprice
FROM {{ ref('bronze_part') }}

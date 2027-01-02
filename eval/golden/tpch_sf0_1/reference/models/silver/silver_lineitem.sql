{{ config(materialized='table') }}

SELECT
    CAST(NULLIF(l_orderkey, '') AS INTEGER) AS l_orderkey,
    CAST(NULLIF(l_linenumber, '') AS INTEGER) AS l_linenumber,
    CAST(NULLIF(l_partkey, '') AS INTEGER) AS l_partkey,
    CAST(NULLIF(l_suppkey, '') AS INTEGER) AS l_suppkey,
    CAST(NULLIF(l_quantity, '') AS DECIMAL(15,2)) AS l_quantity,
    CAST(NULLIF(l_extendedprice, '') AS DECIMAL(15,2)) AS l_extendedprice,
    CAST(NULLIF(l_discount, '') AS DECIMAL(15,2)) AS l_discount,
    CAST(NULLIF(l_tax, '') AS DECIMAL(15,2)) AS l_tax
FROM {{ ref('bronze_lineitem') }}

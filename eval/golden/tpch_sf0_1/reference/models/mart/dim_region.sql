{{ config(materialized='table') }}

SELECT
    r_regionkey,
    r_name
FROM {{ ref('silver_region') }}

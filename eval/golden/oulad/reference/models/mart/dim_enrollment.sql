{{ config(materialized='table') }}

SELECT
    *,
    date_unregistration IS NOT NULL AS has_unregistered
FROM {{ ref('silver_enrollment') }}

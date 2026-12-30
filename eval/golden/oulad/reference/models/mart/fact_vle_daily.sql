{{ config(materialized='table') }}

SELECT code_module, code_presentation, id_student, id_site, date, sum_click
FROM {{ ref('silver_vle_daily') }}

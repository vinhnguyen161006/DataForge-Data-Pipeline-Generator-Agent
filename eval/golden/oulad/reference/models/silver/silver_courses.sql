{{ config(materialized='table') }}

SELECT
    code_module,
    code_presentation,
    CAST(module_presentation_length AS INTEGER) AS module_presentation_length
FROM {{ ref('bronze_courses') }}

{{ config(materialized='table') }}

SELECT code_module, code_presentation, module_presentation_length
FROM {{ ref('silver_courses') }}

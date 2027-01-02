{{ config(materialized='table') }}

SELECT
    CAST(id_assessment AS INTEGER) AS id_assessment,
    code_module,
    code_presentation,
    assessment_type,
    CAST(NULLIF(date, '') AS INTEGER) AS date,
    CAST(weight AS DECIMAL(6, 2)) AS weight
FROM {{ ref('bronze_assessments') }}

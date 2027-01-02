{{ config(materialized='table') }}

SELECT
    CAST(id_assessment AS INTEGER) AS id_assessment,
    CAST(id_student AS INTEGER) AS id_student,
    CAST(NULLIF(date_submitted, '') AS INTEGER) AS date_submitted,
    CAST(is_banked AS INTEGER) AS is_banked,
    CAST(NULLIF(score, '') AS DECIMAL(6, 2)) AS score
FROM {{ ref('bronze_studentassessment') }}
WHERE NULLIF(id_assessment, '') IS NOT NULL
    AND NULLIF(id_student, '') IS NOT NULL
    AND COALESCE(CAST(NULLIF(score, '') AS DECIMAL(6, 2)), 0) BETWEEN 0 AND 100

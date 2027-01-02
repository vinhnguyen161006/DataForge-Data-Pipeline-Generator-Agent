{{ config(materialized='table') }}

SELECT
    *,
    CASE
        WHEN NULLIF(id_assessment, '') IS NULL OR NULLIF(id_student, '') IS NULL THEN 'missing key'
        ELSE 'score outside 0 to 100'
    END AS reason
FROM {{ ref('bronze_studentassessment') }}
WHERE NULLIF(id_assessment, '') IS NULL
    OR NULLIF(id_student, '') IS NULL
    OR CAST(NULLIF(score, '') AS DECIMAL(6, 2)) NOT BETWEEN 0 AND 100

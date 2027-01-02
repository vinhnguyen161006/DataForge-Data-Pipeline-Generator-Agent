{{ config(materialized='table') }}

SELECT
    submission.id_assessment,
    submission.id_student,
    assessment.code_module,
    assessment.code_presentation,
    submission.date_submitted,
    submission.is_banked,
    submission.score
FROM {{ ref('silver_submission') }} AS submission
LEFT JOIN {{ ref('silver_assessments') }} AS assessment
    ON assessment.id_assessment = submission.id_assessment

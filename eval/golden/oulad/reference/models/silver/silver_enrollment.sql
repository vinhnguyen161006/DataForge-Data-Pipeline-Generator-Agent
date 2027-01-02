{{ config(materialized='table') }}

SELECT
    info.code_module,
    info.code_presentation,
    CAST(info.id_student AS INTEGER) AS id_student,
    info.gender,
    info.region,
    info.highest_education,
    COALESCE(NULLIF(info.imd_band, ''), 'Unknown') AS imd_band,
    info.age_band,
    CAST(info.num_of_prev_attempts AS INTEGER) AS num_of_prev_attempts,
    CAST(info.studied_credits AS INTEGER) AS studied_credits,
    info.disability,
    info.final_result,
    CAST(NULLIF(registration.date_registration, '') AS INTEGER) AS date_registration,
    CAST(NULLIF(registration.date_unregistration, '') AS INTEGER) AS date_unregistration
FROM {{ ref('bronze_studentinfo') }} AS info
LEFT JOIN {{ ref('bronze_studentregistration') }} AS registration
    ON registration.code_module = info.code_module
    AND registration.code_presentation = info.code_presentation
    AND registration.id_student = info.id_student
WHERE NULLIF(info.id_student, '') IS NOT NULL

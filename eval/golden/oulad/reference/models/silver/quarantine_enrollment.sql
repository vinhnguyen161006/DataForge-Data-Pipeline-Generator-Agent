{{ config(materialized='table') }}

SELECT *, 'missing id_student' AS reason
FROM {{ ref('bronze_studentinfo') }}
WHERE NULLIF(id_student, '') IS NULL

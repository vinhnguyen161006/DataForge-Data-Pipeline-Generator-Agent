{{ config(materialized='table') }}

SELECT
    code_module,
    code_presentation,
    CAST(id_student AS INTEGER) AS id_student,
    CAST(id_site AS INTEGER) AS id_site,
    CAST(date AS INTEGER) AS date,
    SUM(CAST(sum_click AS INTEGER)) AS sum_click
FROM {{ ref('bronze_studentvle') }}
WHERE CAST(sum_click AS INTEGER) >= 1
GROUP BY code_module, code_presentation, id_student, id_site, date

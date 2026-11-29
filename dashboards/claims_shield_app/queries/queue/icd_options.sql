-- Billable ICD-10-CM codes the crosswalk accepts for this CPT (coder fix dropdown)
SELECT x.icd10_code AS CODE, r.description AS DESCRIPTION
FROM STARTER_KIT.cpt_icd_crosswalk x
JOIN STARTER_KIT.code_reference r ON r.code = x.icd10_code AND r.code_system = 'ICD-10-CM'
WHERE x.cpt_code = {cpt!s} AND x.is_valid AND r.is_billable AND r.termination_date IS NULL
ORDER BY x.icd10_code

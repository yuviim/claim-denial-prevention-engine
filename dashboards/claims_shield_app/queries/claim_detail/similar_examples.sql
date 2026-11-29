-- Most recent denials for the same payer x CPT, exact diagnosis first
WITH tgt AS (SELECT payer_id, cpt_code, icd10_code FROM STARTER_KIT.claims WHERE claim_id = {claim_id!s})
SELECT c.claim_id AS CLAIM_ID, TO_CHAR(d.denial_date, 'YYYY-MM-DD') AS DENIAL_DATE, c.icd10_code AS ICD,
       c.modifier AS MODIFIER, d.carc_code AS CARC, d.rarc_code AS RARC, d.appeal_status AS APPEAL_STATUS,
       CAST(d.denied_amount AS DOUBLE) AS DENIED_AMT, CAST(d.recovery_amount AS DOUBLE) AS RECOVERED
FROM STARTER_KIT.denial_history d
JOIN STARTER_KIT.claims c ON c.claim_id = d.claim_id
JOIN tgt t ON c.payer_id = t.payer_id AND c.cpt_code = t.cpt_code
WHERE c.claim_id <> {claim_id!s}
ORDER BY CASE WHEN c.icd10_code = t.icd10_code THEN 0 ELSE 1 END, d.denial_date DESC
LIMIT 6

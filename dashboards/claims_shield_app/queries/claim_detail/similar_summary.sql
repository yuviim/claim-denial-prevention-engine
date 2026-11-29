-- History for this payer x CPT (and the exact payer x CPT x ICD-10 combination)
WITH tgt AS (SELECT payer_id, cpt_code, icd10_code FROM STARTER_KIT.claims WHERE claim_id = {claim_id!s}),
h AS (
    SELECT c.status, c.icd10_code, d.appeal_status, CAST(d.recovery_amount AS DOUBLE) AS recovery_amount,
           CASE WHEN c.icd10_code = t.icd10_code THEN 1 ELSE 0 END AS same_icd
    FROM STARTER_KIT.claims c
    JOIN tgt t ON c.payer_id = t.payer_id AND c.cpt_code = t.cpt_code
    LEFT JOIN STARTER_KIT.denial_history d ON d.claim_id = c.claim_id
    WHERE c.status IN ('PAID', 'DENIED') AND c.claim_id <> {claim_id!s}
)
SELECT COUNT(*) AS CLAIMS,
       SUM(CASE WHEN status = 'DENIED' THEN 1 ELSE 0 END) AS DENIED,
       SUM(same_icd) AS SAME_ICD_CLAIMS,
       SUM(CASE WHEN same_icd = 1 AND status = 'DENIED' THEN 1 ELSE 0 END) AS SAME_ICD_DENIED,
       SUM(CASE WHEN appeal_status IN ('WON', 'LOST') THEN 1 ELSE 0 END) AS APPEALS_DECIDED,
       SUM(CASE WHEN appeal_status = 'WON' THEN 1 ELSE 0 END) AS APPEALS_WON,
       CAST(SUM(COALESCE(recovery_amount, 0)) AS DOUBLE) AS RECOVERED
FROM h

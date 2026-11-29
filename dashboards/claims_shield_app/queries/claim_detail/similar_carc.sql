-- Why this payer denies this CPT, and how appeals went
WITH tgt AS (SELECT payer_id, cpt_code FROM STARTER_KIT.claims WHERE claim_id = {claim_id!s})
SELECT d.carc_code AS CARC, COALESCE(r.category, 'Other') AS CATEGORY, COUNT(*) AS DENIALS,
       SUM(CASE WHEN d.appeal_status = 'WON' THEN 1 ELSE 0 END) AS WON,
       SUM(CASE WHEN d.appeal_status IN ('WON', 'LOST') THEN 1 ELSE 0 END) AS DECIDED
FROM STARTER_KIT.denial_history d
JOIN STARTER_KIT.claims c ON c.claim_id = d.claim_id
JOIN tgt t ON c.payer_id = t.payer_id AND c.cpt_code = t.cpt_code
LEFT JOIN STARTER_KIT.carc_reference r ON r.carc_code = d.carc_code
GROUP BY d.carc_code, r.category
ORDER BY DENIALS DESC

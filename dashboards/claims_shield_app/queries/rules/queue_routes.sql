-- Actual current routes of one payer's pending claims (cross-check for the what-if simulator)
SELECT c.cpt_code AS CPT, sc.recommended_action AS ROUTE, COUNT(*) AS N
FROM STARTER_KIT.CLAIMS c JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = c.claim_id
WHERE c.status = 'PENDING' AND c.payer_id = {payer!s}
GROUP BY c.cpt_code, sc.recommended_action

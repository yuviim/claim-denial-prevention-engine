-- Pre-submit queue by recommended action
SELECT COALESCE(s.recommended_action, 'UNSCORED') AS REC_ACTION,
       COUNT(*) AS CLAIMS,
       CAST(SUM(c.amount) AS DOUBLE) AS BILLED_AMT
FROM STARTER_KIT.claims c
LEFT JOIN STARTER_KIT.claim_scores s ON s.claim_id = c.claim_id
WHERE c.status = 'PENDING'
  AND ({payer!s} IS NULL OR c.payer_id = {payer!s})
  AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
GROUP BY COALESCE(s.recommended_action, 'UNSCORED')

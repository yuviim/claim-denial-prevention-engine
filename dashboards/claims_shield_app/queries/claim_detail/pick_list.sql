-- Claim picker: riskiest pending claims in scope
SELECT q.claim_id AS OPT_VALUE,
       q.claim_id || '  ·  risk ' || TO_CHAR(ROUND(q.risk_score)) || '  ·  ' || q.payer_name || ' ' || q.cpt_code AS OPT_LABEL
FROM STARTER_KIT.v_presubmit_queue q
WHERE ({coder!s} IS NULL OR q.coder_id = {coder!s})
ORDER BY q.risk_score DESC
LIMIT 300

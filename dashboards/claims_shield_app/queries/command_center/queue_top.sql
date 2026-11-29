-- Fix-first worklist: riskiest pending dollars first (risk x billed amount)
SELECT q.claim_id AS CLAIM_ID, q.payer_name AS PAYER, q.cpt_code AS CPT, q.icd10_code AS ICD,
       q.modifier AS MODIFIER, CAST(q.amount AS DOUBLE) AS AMOUNT,
       CAST(q.risk_score AS DOUBLE) AS RISK_SCORE, q.recommended_action AS REC_ACTION,
       JSON_VALUE(q.top_factors, '$[0].label') AS TOP_FACTOR,
       JSON_VALUE(q.top_factors, '$[0].fix') AS TOP_FIX,
       q.days_left_to_filing_limit AS FILING_DAYS_LEFT,
       q.override_reason AS OVERRIDE_REASON
FROM STARTER_KIT.v_presubmit_queue q
WHERE q.recommended_action IN ('BLOCK', 'REVIEW')
  AND ({payer!s} IS NULL OR q.payer_id = {payer!s})
  AND ({coder!s} IS NULL OR q.coder_id = {coder!s})
ORDER BY q.risk_score * q.amount DESC
LIMIT 10

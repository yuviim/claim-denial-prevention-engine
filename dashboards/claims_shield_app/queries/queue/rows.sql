-- Pre-submit queue grid: every PENDING claim in scope, worst first
WITH last_act AS (
    SELECT claim_id, action_type, created_at,
           ROW_NUMBER() OVER (PARTITION BY claim_id ORDER BY action_id DESC) AS rn
    FROM STARTER_KIT.claim_actions
)
SELECT q.claim_id AS CLAIM_ID, TO_CHAR(q.service_date, 'YYYY-MM-DD') AS SERVICE_DATE,
       q.payer_id AS PAYER_ID, q.payer_name AS PAYER, q.provider_name AS PROVIDER, q.specialty AS SPECIALTY,
       q.coder_id AS CODER_ID, q.cpt_code AS CPT, q.modifier AS MODIFIER, q.icd10_code AS ICD,
       CAST(q.amount AS DOUBLE) AS AMOUNT, CAST(q.risk_score AS DOUBLE) AS RISK_SCORE,
       q.recommended_action AS REC_ACTION, JSON_VALUE(q.top_factors, '$[0].label') AS TOP_FACTOR,
       q.coding_verdict AS CODING, CAST(q.pa_probability AS DOUBLE) AS PA_PROB, q.has_prior_auth AS HAS_PA,
       q.days_left_to_filing_limit AS FILING_DAYS_LEFT, q.override_reason AS OVERRIDE_REASON,
       la.action_type AS LAST_ACTION, m.source_ref AS SOURCE_REF,
       -- short guardrail label for the grid (full text in OVERRIDE_REASON, shown as tooltip)
       CASE WHEN q.ncci_edit IS NOT NULL
                 THEN 'NCCI: ' || q.cpt_code || ' bundled into ' || SUBSTR(q.ncci_edit, INSTR(q.ncci_edit, 'into CPT ') + 9, 5)
            WHEN q.override_reason LIKE 'Coding edit failed%' THEN 'Coding edit failed'
            WHEN q.override_reason LIKE '%prior auth%' THEN 'Prior auth missing' END AS GUARDRAIL
FROM STARTER_KIT.v_presubmit_queue q
LEFT JOIN last_act la ON la.claim_id = q.claim_id AND la.rn = 1
LEFT JOIN STARTER_KIT.import_claim_map m ON m.claim_id = q.claim_id
WHERE ({route!s} IS NULL OR q.recommended_action = {route!s})
  AND ({payer!s} IS NULL OR q.payer_id = {payer!s})
  AND ({coder!s} IS NULL OR q.coder_id = {coder!s})
ORDER BY CASE q.recommended_action WHEN 'BLOCK' THEN 1 WHEN 'REVIEW' THEN 2 ELSE 3 END,
         q.risk_score * q.amount DESC
LIMIT 2000

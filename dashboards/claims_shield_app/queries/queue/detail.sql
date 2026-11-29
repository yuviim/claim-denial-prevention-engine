-- One claim (any status) with its scores, flags and the payer active on the date of service
SELECT c.claim_id AS CLAIM_ID, c.status AS STATUS, TO_CHAR(c.service_date, 'YYYY-MM-DD') AS SERVICE_DATE,
       c.payer_id AS PAYER_ID, py.name AS PAYER, c.cpt_code AS CPT, c.modifier AS MODIFIER,
       c.icd10_code AS ICD, CAST(c.amount AS DOUBLE) AS AMOUNT, c.prior_auth_number AS PA_NUMBER,
       pv.name AS PROVIDER, pv.specialty AS SPECIALTY, c.coder_id AS CODER_ID, cd.name AS CODER_NAME,
       CAST(s.risk_score AS DOUBLE) AS RISK_SCORE, s.recommended_action AS REC_ACTION,
       s.top_factors AS TOP_FACTORS, s.coding_verdict AS CODING_VERDICT, s.coding_result AS CODING_RESULT,
       CAST(s.pa_probability AS DOUBLE) AS PA_PROB, s.override_reason AS OVERRIDE_REASON,
       TO_CHAR(s.scored_at, 'YYYY-MM-DD HH24:MI') AS SCORED_AT, s.model_version AS MODEL_VERSION,
       f.requires_prior_auth AS REQ_PA, f.is_eligibility_gap AS ELIG_GAP, f.laterality_required AS LAT_REQ,
       f.is_filing_late AS FILING_LATE, f.days_left_to_filing_limit AS FILING_DAYS_LEFT,
       f.filing_limit_days AS FILING_LIMIT, ap.active_payer AS ACTIVE_PAYER
FROM STARTER_KIT.claims c
JOIN STARTER_KIT.payers py          ON py.payer_id = c.payer_id
JOIN STARTER_KIT.providers pv       ON pv.provider_id = c.provider_id
JOIN STARTER_KIT.claim_features_v f ON f.claim_id = c.claim_id
LEFT JOIN STARTER_KIT.coders cd     ON cd.coder_id = c.coder_id
LEFT JOIN STARTER_KIT.claim_scores s ON s.claim_id = c.claim_id
LEFT JOIN (   -- coverage in force on the date of service (Exasol: no BETWEEN in correlated subselects)
    SELECT c2.claim_id, MAX(e.payer_id) AS active_payer
    FROM STARTER_KIT.claims c2
    JOIN STARTER_KIT.eligibility e
      ON e.patient_id = c2.patient_id
     AND c2.service_date BETWEEN e.effective_date AND COALESCE(e.term_date, DATE '9999-12-31')
    WHERE c2.claim_id = {claim_id!s}
    GROUP BY c2.claim_id
) ap ON ap.claim_id = c.claim_id
WHERE c.claim_id = {claim_id!s}

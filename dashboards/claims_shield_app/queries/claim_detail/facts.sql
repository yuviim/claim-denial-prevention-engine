-- One claim: header facts, scores, features and the payer x CPT routing thresholds
SELECT c.claim_id AS CLAIM_ID, c.status AS STATUS, c.coder_id AS CODER_ID, cd.name AS CODER_NAME,
       TO_CHAR(c.service_date, 'YYYY-MM-DD') AS SERVICE_DATE, TO_CHAR(c.submit_date, 'YYYY-MM-DD') AS SUBMIT_DATE,
       c.payer_id AS PAYER_ID, py.name AS PAYER, py.payer_type AS PAYER_TYPE, c.cpt_code AS CPT,
       cpt.description AS CPT_DESC, c.modifier AS MODIFIER, c.icd10_code AS ICD, icd.description AS ICD_DESC,
       c.place_of_service AS POS, CAST(c.amount AS DOUBLE) AS AMOUNT, c.prior_auth_number AS PA_NUMBER,
       pv.name AS PROVIDER, pv.npi AS NPI, pv.specialty AS SPECIALTY,
       CAST(s.risk_score AS DOUBLE) AS RISK_SCORE, s.risk_band AS RISK_BAND, s.recommended_action AS REC_ACTION,
       s.coding_verdict AS CODING_VERDICT, s.coding_result AS CODING_RESULT, CAST(s.pa_probability AS DOUBLE) AS PA_PROB,
       s.override_reason AS OVERRIDE_REASON, s.model_version AS MODEL_VERSION,
       TO_CHAR(s.scored_at, 'YYYY-MM-DD HH24:MI') AS SCORED_AT,
       f.days_to_submit AS DAYS_TO_SUBMIT, f.days_left_to_filing_limit AS FILING_DAYS_LEFT,
       f.filing_limit_days AS FILING_LIMIT, f.is_filing_late AS FILING_LATE, f.requires_prior_auth AS REQ_PA,
       f.is_eligibility_gap AS ELIG_GAP, f.plan_type AS PLAN_TYPE, CAST(f.copay AS DOUBLE) AS COPAY,
       CAST(f.deductible_remaining AS DOUBLE) AS DEDUCTIBLE_REMAINING, f.patient_age AS PATIENT_AGE,
       f.coder_credential AS CODER_CREDENTIAL, CAST(f.coder_error_rate AS DOUBLE) AS CODER_ERROR_RATE,
       f.coder_years_experience AS CODER_YEARS, f.auto_submit_threshold AS AUTO_THRESHOLD,
       f.block_threshold AS BLOCK_THRESHOLD, f.is_denied AS IS_DENIED, f.denial_carc AS DENIAL_CARC
FROM STARTER_KIT.claims c
JOIN STARTER_KIT.payers py           ON py.payer_id = c.payer_id
JOIN STARTER_KIT.providers pv        ON pv.provider_id = c.provider_id
JOIN STARTER_KIT.claim_features_v f  ON f.claim_id = c.claim_id
LEFT JOIN STARTER_KIT.coders cd      ON cd.coder_id = c.coder_id
LEFT JOIN STARTER_KIT.claim_scores s ON s.claim_id = c.claim_id
LEFT JOIN STARTER_KIT.code_reference cpt ON cpt.code = c.cpt_code AND cpt.code_system = 'CPT'
LEFT JOIN STARTER_KIT.code_reference icd ON icd.code = c.icd10_code AND icd.code_system = 'ICD-10-CM'
WHERE c.claim_id = {claim_id!s}

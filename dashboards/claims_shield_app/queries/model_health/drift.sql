-- Feature + prediction drift (PSI), computed in-database by STARTER_KIT.FEATURE_DRIFT.
-- BASELINE = training window (adjudicated, service before go-live); CURRENT = last 30 days of service + all pending.
WITH a AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.CLAIMS),
f AS (
    SELECT v.*, sc.risk_score AS score,
           CASE WHEN v.service_date < TO_DATE({go_live!s}, 'YYYY-MM-DD') AND v.is_denied IS NOT NULL THEN 'BASELINE'
                WHEN v.status = 'PENDING' OR v.service_date >= ADD_DAYS(a.as_of, -30) THEN 'CURRENT' END AS segment
    FROM STARTER_KIT.CLAIM_FEATURES_V v CROSS JOIN a
    LEFT JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = v.claim_id
),
-- uniform sample of <= ~250K claims per segment BEFORE the UDF: only the sample crosses into Python, so drift
-- costs the same at 50K or 50M claims (below the cap every row is kept - results identical)
seg AS (SELECT f.*, COUNT(*) OVER (PARTITION BY f.segment) AS seg_n FROM f WHERE f.segment IS NOT NULL),
smp AS (SELECT * FROM seg WHERE RANDOM() < LEAST(1, 250000 / seg_n)),
x AS (
    SELECT 'risk_score (prediction)' AS feature, 'NUM' AS kind, segment, CAST(score AS DOUBLE) AS num_value,
           CAST(NULL AS VARCHAR(100)) AS cat_value FROM smp UNION ALL
    SELECT 'log_amount', 'NUM', segment, CAST(log_amount AS DOUBLE), NULL FROM smp UNION ALL
    SELECT 'days_to_submit', 'NUM', segment, CAST(days_to_submit AS DOUBLE), NULL FROM smp UNION ALL
    SELECT 'coder_error_rate', 'NUM', segment, CAST(coder_error_rate AS DOUBLE), NULL FROM smp UNION ALL
    SELECT 'patient_age', 'NUM', segment, CAST(patient_age AS DOUBLE), NULL FROM smp UNION ALL
    SELECT 'payer_id', 'CAT', segment, NULL, payer_id FROM smp UNION ALL
    SELECT 'cpt_code', 'CAT', segment, NULL, cpt_code FROM smp UNION ALL
    SELECT 'specialty', 'CAT', segment, NULL, specialty FROM smp UNION ALL
    SELECT 'is_pa_missing', 'CAT', segment, NULL, TO_CHAR(is_pa_missing) FROM smp UNION ALL
    SELECT 'is_dx_cpt_valid', 'CAT', segment, NULL, TO_CHAR(is_dx_cpt_valid) FROM smp UNION ALL
    SELECT 'is_invalid_icd', 'CAT', segment, NULL, TO_CHAR(is_invalid_icd) FROM smp UNION ALL
    SELECT 'is_eligibility_gap', 'CAT', segment, NULL, TO_CHAR(is_eligibility_gap) FROM smp UNION ALL
    SELECT 'is_filing_late', 'CAT', segment, NULL, TO_CHAR(is_filing_late) FROM smp
)
SELECT STARTER_KIT.FEATURE_DRIFT(feature, kind, segment, num_value, cat_value)
FROM x GROUP BY feature

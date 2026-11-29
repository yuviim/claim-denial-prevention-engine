-- Actionable federated findings on PENDING claims (Exasol claims joined live to the EHR)
SELECT m.claim_id AS CLAIM_ID, CAST('Approved auth in EHR, not on claim' AS VARCHAR(60)) AS FINDING,
       CAST(m.ehr_auth_number AS VARCHAR(30)) AS EHR_VALUE,
       CAST(TO_CHAR(m.ehr_decision_date, 'YYYY-MM-DD') AS VARCHAR(10)) AS EHR_DATE,
       q.payer_name AS PAYER, q.cpt_code AS CPT, CAST(q.risk_score AS DOUBLE) AS RISK_SCORE,
       q.recommended_action AS REC_ACTION
FROM STARTER_KIT.V_EHR_AUTH_MATCH m JOIN STARTER_KIT.V_PRESUBMIT_QUEUE q ON q.claim_id = m.claim_id
WHERE m.approved_auth_not_on_claim
UNION ALL
SELECT v.claim_id, CAST(CASE v.coverage_status WHEN 'NO_COVERAGE' THEN 'No EHR-verified coverage on DOS'
                        ELSE 'EHR shows a different payer on DOS' END AS VARCHAR(60)),
       CAST(v.ehr_verified_payer AS VARCHAR(30)), CAST(NULL AS VARCHAR(10)), q.payer_name, q.cpt_code, CAST(q.risk_score AS DOUBLE), q.recommended_action
FROM STARTER_KIT.V_EHR_COVERAGE_CHECK v JOIN STARTER_KIT.V_PRESUBMIT_QUEUE q ON q.claim_id = v.claim_id
WHERE v.coverage_status <> 'OK'
ORDER BY 7 DESC
LIMIT 200

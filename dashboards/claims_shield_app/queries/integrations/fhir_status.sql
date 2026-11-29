-- FHIR R4 connector: latest sync run + findings computed from the synced FHIR data
SELECT r.fhir_source AS FHIR_SOURCE, r.base_url AS BASE_URL, r.run_status AS RUN_STATUS,
       TO_CHAR(r.started_at, 'YYYY-MM-DD HH24:MI:SS') AS STARTED_AT,
       SECONDS_BETWEEN(CURRENT_TIMESTAMP, r.started_at) AS AGE_S,
       r.patients AS PATIENTS, r.resolved AS RESOLVED, r.coverage AS COVERAGE_N, r.preauth AS PREAUTH_N,
       r.documents AS DOCUMENTS_N, r.http_calls AS HTTP_CALLS, r.duration_ms AS DURATION_MS, r.error_text AS ERROR_TEXT,
       a.n AS AUTH_NOT_ON_CLAIM, v.n AS COVERAGE_PROBLEMS, u.n AS UNSIGNED_DOCS,
       fa.n AS FED_AUTH_SYNCED, fv.n AS FED_COVERAGE_SYNCED, nl.n AS UNSYNCED_PATIENTS
FROM (SELECT * FROM FHIR.SYNC_RUNS ORDER BY started_at DESC LIMIT 1) r
CROSS JOIN (SELECT COUNT(DISTINCT claim_id) AS n FROM FHIR.V_AUTH_MATCH
            WHERE claim_status = 'PENDING' AND approved_auth_not_on_claim) a
CROSS JOIN (SELECT COUNT(*) AS n FROM FHIR.V_COVERAGE_CHECK WHERE coverage_status <> 'OK') v
CROSS JOIN (SELECT COUNT(*) AS n FROM FHIR.DOCUMENT WHERE NOT signed) u
-- the live PostgreSQL federation restricted to the same (synced) patients: like-for-like cross-check
CROSS JOIN (SELECT COUNT(DISTINCT m.claim_id) AS n FROM STARTER_KIT.V_EHR_AUTH_MATCH m
            JOIN STARTER_KIT.CLAIMS c ON c.claim_id = m.claim_id
            JOIN FHIR.PATIENT_LINK l ON l.patient_id = c.patient_id
            WHERE m.claim_status = 'PENDING' AND m.approved_auth_not_on_claim) fa
CROSS JOIN (SELECT COUNT(*) AS n FROM STARTER_KIT.V_EHR_COVERAGE_CHECK k
            JOIN STARTER_KIT.CLAIMS c ON c.claim_id = k.claim_id
            JOIN FHIR.PATIENT_LINK l ON l.patient_id = c.patient_id
            WHERE k.coverage_status <> 'OK') fv
CROSS JOIN (SELECT COUNT(DISTINCT patient_id) AS n FROM STARTER_KIT.CLAIMS
            WHERE status = 'PENDING' AND patient_id NOT IN (SELECT patient_id FROM FHIR.PATIENT_LINK)) nl

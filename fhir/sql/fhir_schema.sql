-- =====================================================================================
-- Claims Shield — FHIR connector landing zone (schema FHIR) + findings views
--
-- Filled by fhir/sync_fhir.py from any FHIR R4 source (local HAPI demo, Epic, Oracle Health, ABDM ...).
-- Minimum necessary: no names, birth dates, addresses or member/subscriber IDs are stored - only what the
-- denial checks need (who covers the patient when, which auths exist, which documents are signed).
-- `fhir_source` keeps several FHIR endpoints side by side (e.g. 'local-hapi', 'epic-sandbox').
-- Findings views use the SAME matching rules as the PostgreSQL federation views (STARTER_KIT.V_EHR_*),
-- so the two integration paths can be cross-checked.
-- =====================================================================================
CREATE SCHEMA IF NOT EXISTS FHIR;

CREATE TABLE IF NOT EXISTS FHIR.SYNC_RUNS (
    run_id       VARCHAR(40)   NOT NULL,
    fhir_source  VARCHAR(40)   NOT NULL,
    base_url     VARCHAR(300)  NOT NULL,
    started_at   TIMESTAMP     NOT NULL,
    finished_at  TIMESTAMP,
    run_status   VARCHAR(10)   NOT NULL,     -- RUNNING | OK | FAILED
    patients     DECIMAL(10,0),              -- patients requested (pending-claim population)
    resolved     DECIMAL(10,0),              -- found on the FHIR server by MRN
    coverage     DECIMAL(10,0),
    preauth      DECIMAL(10,0),
    documents    DECIMAL(10,0),
    http_calls   DECIMAL(10,0),
    duration_ms  DOUBLE,
    error_text   VARCHAR(2000),
    CONSTRAINT pk_fhir_runs PRIMARY KEY (run_id) ENABLE
);

CREATE TABLE IF NOT EXISTS FHIR.PATIENT_LINK (
    fhir_source      VARCHAR(40)  NOT NULL,
    patient_id       VARCHAR(10)  NOT NULL,   -- Claims Shield pseudonymous patient id (= MRN identifier)
    fhir_patient_id  VARCHAR(100) NOT NULL,
    synced_at        TIMESTAMP    NOT NULL,
    CONSTRAINT pk_fhir_patient_link PRIMARY KEY (fhir_source, patient_id) ENABLE
);

CREATE TABLE IF NOT EXISTS FHIR.COVERAGE (
    fhir_source          VARCHAR(40)  NOT NULL,
    fhir_id              VARCHAR(100) NOT NULL,
    patient_id           VARCHAR(10)  NOT NULL,
    payer_id             VARCHAR(20),
    plan_type            VARCHAR(30),
    coverage_status      VARCHAR(20),
    period_start         DATE,
    period_end           DATE,
    verification_source  VARCHAR(40),
    last_updated         TIMESTAMP,
    synced_at            TIMESTAMP    NOT NULL,
    CONSTRAINT pk_fhir_coverage PRIMARY KEY (fhir_source, fhir_id) ENABLE
);

CREATE TABLE IF NOT EXISTS FHIR.PREAUTH (
    fhir_source   VARCHAR(40)  NOT NULL,
    fhir_id       VARCHAR(100) NOT NULL,
    patient_id    VARCHAR(10)  NOT NULL,
    payer_id      VARCHAR(20),
    auth_number   VARCHAR(40),
    cpt_code      VARCHAR(5),
    disposition   VARCHAR(20),               -- APPROVED | DENIED | PENDED (ClaimResponse.disposition)
    outcome       VARCHAR(20),               -- complete | error | queued | partial
    period_start  DATE,
    period_end    DATE,
    decision_at   TIMESTAMP,
    synced_at     TIMESTAMP    NOT NULL,
    CONSTRAINT pk_fhir_preauth PRIMARY KEY (fhir_source, fhir_id) ENABLE
);

CREATE TABLE IF NOT EXISTS FHIR.DOCUMENT (
    fhir_source   VARCHAR(40)  NOT NULL,
    fhir_id       VARCHAR(100) NOT NULL,
    patient_id    VARCHAR(10)  NOT NULL,
    doc_type      VARCHAR(40),
    loinc_code    VARCHAR(20),
    cpt_code      VARCHAR(5),
    signed        BOOLEAN,                    -- DocumentReference.docStatus = final
    doc_date      TIMESTAMP,
    service_date  DATE,
    author_npi    VARCHAR(10),
    synced_at     TIMESTAMP    NOT NULL,
    CONSTRAINT pk_fhir_document PRIMARY KEY (fhir_source, fhir_id) ENABLE
);

CREATE OR REPLACE VIEW FHIR.V_AUTH_MATCH AS
SELECT a.fhir_source, c.claim_id, c.status AS claim_status, c.prior_auth_number AS claim_auth_number,
       a.auth_number AS fhir_auth_number, a.disposition AS fhir_auth_status, a.decision_at AS fhir_decision_at,
       a.period_start, a.period_end,
       CASE WHEN c.prior_auth_number IS NULL AND a.disposition = 'APPROVED' THEN TRUE ELSE FALSE END
           AS approved_auth_not_on_claim
FROM STARTER_KIT.CLAIMS c
JOIN FHIR.PREAUTH a
  ON a.patient_id = c.patient_id AND a.payer_id = c.payer_id AND a.cpt_code = c.cpt_code
 AND c.service_date BETWEEN a.period_start AND a.period_end
COMMENT IS 'FHIR: claims matched to EHR prior authorizations (ClaimResponse use=preauthorization). No PHI.';

CREATE OR REPLACE VIEW FHIR.V_COVERAGE_CHECK AS
SELECT l.fhir_source, c.claim_id, c.status AS claim_status, c.payer_id AS billed_payer, v.payer_id AS fhir_verified_payer,
       v.plan_type AS fhir_plan_type, v.verification_source,
       CASE WHEN v.payer_id IS NULL THEN 'NO_COVERAGE'
            WHEN v.payer_id <> c.payer_id THEN 'PAYER_MISMATCH' ELSE 'OK' END AS coverage_status
FROM STARTER_KIT.CLAIMS c
JOIN FHIR.PATIENT_LINK l ON l.patient_id = c.patient_id
LEFT JOIN FHIR.COVERAGE v
  ON v.fhir_source = l.fhir_source AND v.patient_id = c.patient_id
 AND c.service_date BETWEEN v.period_start AND COALESCE(v.period_end, DATE '9999-12-31')
WHERE c.status = 'PENDING'
COMMENT IS 'FHIR: pending claims vs EHR-verified coverage on the date of service (member IDs never stored).';

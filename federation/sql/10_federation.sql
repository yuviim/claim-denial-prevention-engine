-- =====================================================================================
-- Claims Shield — federation: hospital EHR (PostgreSQL) queried live from Exasol
--
-- Two interchangeable implementations expose the SAME objects (EHR.PRIOR_AUTHORIZATIONS,
-- EHR.CLINICAL_DOCUMENTS, EHR.PATIENT_COVERAGE), so every query and view below works with either:
--
--  A) UDF federation (DEFAULT, works on every edition incl. Exasol Personal nano):
--     PYSHIELD UDF STARTER_KIT.EHR_FETCH reads PostgreSQL live with psycopg, using the Exasol
--     CONNECTION EHR_PG_CONNECTION (Exasol hands the credentials to the UDF; they never appear in SQL).
--     Allow-listed tables/columns only. No data is copied into Exasol.
--
--  B) JDBC virtual schema (full Exasol editions: Personal on AWS, SaaS, on-prem):
--     exasol/postgresql-virtual-schema 4.1.0 with predicate push-down. Adapter + driver are deployed
--     (BucketFS virtual_schemas/, ETL driver registered), but Exasol Personal nano 2026.2.0 fails every
--     IMPORT FROM JDBC with ETL-1100, so B is not used here. To switch: run the commented block at the end.
--
-- The CONNECTION (with the exasol_reader password) is created by federation/deploy_federation.py from
-- the credentials file, so no secret lives here. To federate Neon.tech: change only the CONNECTION.
-- =====================================================================================
CREATE SCHEMA IF NOT EXISTS ADAPTER;

CREATE OR REPLACE JAVA ADAPTER SCRIPT ADAPTER.POSTGRES_JDBC_ADAPTER AS
%scriptclass com.exasol.adapter.RequestDispatcher;
%jar /buckets/bfsdefault/default/virtual_schemas/virtual-schema-dist-14.1.0-postgresql-4.1.0.jar;
%jar /buckets/bfsdefault/default/virtual_schemas/postgresql-42.7.15.jar;
// keep this line: drivers strip a statement's final ';', which would break the last %jar option
/

-- (CONNECTION EHR_PG_CONNECTION created here by deploy_federation.py)

-- ---------------- A) UDF federation ----------------------------------------------------------------
CREATE OR REPLACE PYSHIELD SCALAR SCRIPT STARTER_KIT.EHR_FETCH(table_name VARCHAR(64))
EMITS (...) AS
import re
from urllib.parse import urlparse

import psycopg

# Allow-list: table -> ordered columns. Anything else is rejected; no SQL text is accepted from callers.
TABLES = {
    "prior_authorizations": ["auth_number", "patient_id", "payer_id", "cpt_code", "service_from", "service_to",
                             "status", "decision_date", "requested_by_npi"],
    "clinical_documents": ["doc_id", "patient_id", "service_date", "doc_type", "cpt_code", "signed", "signed_at",
                           "author_npi"],
    "patient_coverage": ["patient_id", "payer_id", "member_id", "plan_type", "effective_date", "term_date",
                         "verified_at", "verification_source"],
}


def _dsn():
    c = exa.get_connection("EHR_PG_CONNECTION")      # credentials resolved by Exasol, never in SQL
    u = urlparse(re.sub(r"^jdbc:", "", c.address))
    return dict(host=u.hostname, port=u.port or 5432, dbname=u.path.lstrip("/"), user=c.user,
                password=c.password, connect_timeout=10, application_name="exasol-claims-shield")


def run(ctx):
    table = (ctx.table_name or "").lower()
    if table not in TABLES:
        raise ValueError("EHR_FETCH: table not allowed: %s" % table)
    cols = ", ".join(TABLES[table])
    with psycopg.connect(**_dsn()) as conn:
        with conn.cursor(name="ehr_fetch") as cur:          # server-side cursor: streams, low memory
            cur.itersize = 5000
            cur.execute("SELECT %s FROM ehr.%s" % (cols, table))
            for row in cur:
                ctx.emit(*row)
/

-- (deploy_federation.py drops a virtual schema EHR from option B first, if one exists)
CREATE SCHEMA IF NOT EXISTS EHR;

CREATE OR REPLACE VIEW EHR.PRIOR_AUTHORIZATIONS AS
SELECT STARTER_KIT.EHR_FETCH('prior_authorizations')
       EMITS (AUTH_NUMBER VARCHAR(20), PATIENT_ID VARCHAR(10), PAYER_ID VARCHAR(20), CPT_CODE VARCHAR(5),
              SERVICE_FROM DATE, SERVICE_TO DATE, STATUS VARCHAR(10), DECISION_DATE DATE,
              REQUESTED_BY_NPI VARCHAR(10))
FROM DUAL
COMMENT IS 'Federated live from the EHR PostgreSQL (UM system prior authorizations).';

CREATE OR REPLACE VIEW EHR.CLINICAL_DOCUMENTS AS
SELECT STARTER_KIT.EHR_FETCH('clinical_documents')
       EMITS (DOC_ID DECIMAL(18,0), PATIENT_ID VARCHAR(10), SERVICE_DATE DATE, DOC_TYPE VARCHAR(30),
              CPT_CODE VARCHAR(5), SIGNED BOOLEAN, SIGNED_AT TIMESTAMP, AUTHOR_NPI VARCHAR(10))
FROM DUAL
COMMENT IS 'Federated live from the EHR PostgreSQL (signed clinical documentation).';

CREATE OR REPLACE VIEW EHR.PATIENT_COVERAGE AS
SELECT STARTER_KIT.EHR_FETCH('patient_coverage')
       EMITS (PATIENT_ID VARCHAR(10), PAYER_ID VARCHAR(20), MEMBER_ID VARCHAR(20), PLAN_TYPE VARCHAR(30),
              EFFECTIVE_DATE DATE, TERM_DATE DATE, VERIFIED_AT TIMESTAMP, VERIFICATION_SOURCE VARCHAR(20))
FROM DUAL
COMMENT IS 'Federated live from the EHR PostgreSQL (verified coverage). Contains member IDs: admin only.';

-- ---------------- federated insight views (STARTER_KIT; no PHI; views run with owner rights) -------
CREATE OR REPLACE VIEW STARTER_KIT.V_EHR_AUTH_MATCH AS
SELECT c.claim_id, c.status AS claim_status, c.prior_auth_number AS claim_auth_number,
       a.auth_number AS ehr_auth_number, a.status AS ehr_auth_status, a.decision_date AS ehr_decision_date,
       a.service_from, a.service_to,
       CASE WHEN c.prior_auth_number IS NULL AND a.status = 'APPROVED' THEN TRUE ELSE FALSE END
           AS approved_auth_not_on_claim
FROM STARTER_KIT.CLAIMS c
JOIN EHR.PRIOR_AUTHORIZATIONS a
  ON a.patient_id = c.patient_id AND a.payer_id = c.payer_id AND a.cpt_code = c.cpt_code
 AND c.service_date BETWEEN a.service_from AND a.service_to
COMMENT IS 'Federated: claims joined live to EHR prior authorizations (PostgreSQL). No PHI.';

CREATE OR REPLACE VIEW STARTER_KIT.V_EHR_CLAIM_DOCS AS
SELECT c.claim_id, d.doc_type, d.signed, d.signed_at, d.author_npi
FROM STARTER_KIT.CLAIMS c
JOIN EHR.CLINICAL_DOCUMENTS d
  ON d.patient_id = c.patient_id AND d.service_date = c.service_date AND d.cpt_code = c.cpt_code
COMMENT IS 'Federated: EHR clinical documents (op notes, imaging, progress notes) per claim. No PHI.';

CREATE OR REPLACE VIEW STARTER_KIT.V_EHR_COVERAGE_CHECK AS
SELECT c.claim_id, c.status AS claim_status, c.payer_id AS billed_payer, v.payer_id AS ehr_verified_payer,
       v.plan_type AS ehr_plan_type, v.verification_source,
       CASE WHEN v.payer_id IS NULL THEN 'NO_COVERAGE'
            WHEN v.payer_id <> c.payer_id THEN 'PAYER_MISMATCH' ELSE 'OK' END AS coverage_status
FROM STARTER_KIT.CLAIMS c
LEFT JOIN EHR.PATIENT_COVERAGE v
  ON v.patient_id = c.patient_id
 AND c.service_date BETWEEN v.effective_date AND COALESCE(v.term_date, DATE '9999-12-31')
WHERE c.status = 'PENDING'
COMMENT IS 'Federated: pending claims vs EHR-verified coverage on DOS (member IDs excluded).';

-- ---------------- B) JDBC virtual schema (full Exasol editions only) ---------------------------------
-- DROP VIEW EHR.PRIOR_AUTHORIZATIONS; DROP VIEW EHR.CLINICAL_DOCUMENTS; DROP VIEW EHR.PATIENT_COVERAGE;
-- DROP SCHEMA EHR;
-- CREATE VIRTUAL SCHEMA EHR USING ADAPTER.POSTGRES_JDBC_ADAPTER
--   WITH CONNECTION_NAME = 'EHR_PG_CONNECTION' SCHEMA_NAME = 'ehr'
--        POSTGRESQL_IDENTIFIER_MAPPING = 'CONVERT_TO_UPPER';
-- (then re-run the three STARTER_KIT.V_EHR_* views above)

-- =====================================================================================
-- Claims Shield — Brick 1: core schema (Exasol)
-- Target schema: STARTER_KIT (the MCP read-only user is already scoped to it)
--
-- Primary keys are ENABLED (Exasol enforces them). Foreign keys are DISABLED:
-- they document the model for BI tools / the MCP server and the optimizer, but don't
-- force a load order or slow down bulk IMPORT.
-- =====================================================================================

CREATE SCHEMA IF NOT EXISTS STARTER_KIT;
OPEN SCHEMA STARTER_KIT;

-- ---------- Reference / dimension tables -------------------------------------------------

CREATE OR REPLACE TABLE payers (
    payer_id            VARCHAR(20)   NOT NULL,
    name                VARCHAR(100)  NOT NULL,
    payer_type          VARCHAR(30)   NOT NULL,      -- COMMERCIAL | MEDICARE_ADVANTAGE | MEDICARE_FFS | MEDICAID_MCO | INTEGRATED
    filing_limit_days   DECIMAL(4,0)  NOT NULL,      -- timely filing limit (CARC CO-29 if exceeded)
    appeal_window_days  DECIMAL(4,0)  NOT NULL,
    avg_denial_rate     DECIMAL(6,4),                -- observed, all adjudicated claims
    CONSTRAINT pk_payers PRIMARY KEY (payer_id) ENABLE
);

CREATE OR REPLACE TABLE payer_rules (
    payer_id               VARCHAR(20)  NOT NULL,
    cpt_code               VARCHAR(5)   NOT NULL,
    auto_submit_threshold  DECIMAL(3,0) NOT NULL,    -- risk_score <  this -> auto-submit
    block_threshold        DECIMAL(3,0) NOT NULL,    -- risk_score >= this -> block, must fix
    requires_prior_auth    BOOLEAN      NOT NULL,
    CONSTRAINT pk_payer_rules PRIMARY KEY (payer_id, cpt_code) ENABLE,
    CONSTRAINT fk_rules_payer FOREIGN KEY (payer_id) REFERENCES payers (payer_id) DISABLE
);

CREATE OR REPLACE TABLE coders (
    coder_id          VARCHAR(10)  NOT NULL,
    name              VARCHAR(100) NOT NULL,
    credential        VARCHAR(10)  NOT NULL,         -- CPC | CCS | CPC-A (AAPC / AHIMA)
    years_experience  DECIMAL(3,0) NOT NULL,
    error_rate        DECIMAL(6,4) NOT NULL,         -- internal audit error rate
    CONSTRAINT pk_coders PRIMARY KEY (coder_id) ENABLE
);

CREATE OR REPLACE TABLE providers (
    provider_id       VARCHAR(10)  NOT NULL,
    npi               CHAR(10)     NOT NULL,         -- Luhn-valid (80840 prefix) NPI
    name              VARCHAR(100) NOT NULL,
    specialty         VARCHAR(50)  NOT NULL,
    taxonomy_code     CHAR(10)     NOT NULL,         -- NUCC provider taxonomy (X12 837 PRV segment)
    primary_coder_id  VARCHAR(10),
    denial_rate_12m   DECIMAL(6,4),
    CONSTRAINT pk_providers PRIMARY KEY (provider_id) ENABLE,
    CONSTRAINT fk_prov_coder FOREIGN KEY (primary_coder_id) REFERENCES coders (coder_id) DISABLE
);

-- PHI lives here: CFO persona gets views that never touch this table.
CREATE OR REPLACE TABLE patients (
    patient_id  VARCHAR(10)  NOT NULL,
    mrn         VARCHAR(15)  NOT NULL,
    first_name  VARCHAR(50)  NOT NULL,
    last_name   VARCHAR(50)  NOT NULL,
    dob         DATE         NOT NULL,
    gender      CHAR(1)      NOT NULL,
    zip3        CHAR(3)      NOT NULL,               -- HIPAA Safe Harbor: 3-digit ZIP only
    CONSTRAINT pk_patients PRIMARY KEY (patient_id) ENABLE
);

-- Coverage episodes (X12 270/271 equivalent). Will later be federated from the EHR (Neon PG).
CREATE OR REPLACE TABLE eligibility (
    patient_id            VARCHAR(10)   NOT NULL,
    payer_id              VARCHAR(20)   NOT NULL,
    member_id             VARCHAR(20)   NOT NULL,
    plan_type             VARCHAR(30)   NOT NULL,
    effective_date        DATE          NOT NULL,
    term_date             DATE,                      -- NULL = coverage active
    copay                 DECIMAL(8,2),
    deductible_remaining  DECIMAL(10,2),
    CONSTRAINT pk_eligibility PRIMARY KEY (patient_id, payer_id, effective_date) ENABLE,
    CONSTRAINT fk_elig_patient FOREIGN KEY (patient_id) REFERENCES patients (patient_id) DISABLE,
    CONSTRAINT fk_elig_payer   FOREIGN KEY (payer_id)   REFERENCES payers (payer_id)   DISABLE
);

-- CPT + ICD-10-CM code master (incl. deleted codes such as M54.5, K21.0)
CREATE OR REPLACE TABLE code_reference (
    code                          VARCHAR(10)   NOT NULL,
    code_system                   VARCHAR(10)   NOT NULL,   -- CPT | ICD-10-CM
    description                   VARCHAR(200)  NOT NULL,
    effective_date                DATE          NOT NULL,
    termination_date              DATE,
    is_billable                   BOOLEAN       NOT NULL,
    laterality_modifier_required  BOOLEAN       NOT NULL,   -- RT/LT required on 837P SV1
    base_charge                   DECIMAL(10,2),
    CONSTRAINT pk_code_reference PRIMARY KEY (code, code_system) ENABLE
);

-- Medically consistent CPT <-> ICD-10 pairs (LCD/NCD-style). Ground truth for coding_accuracy_checker.
CREATE OR REPLACE TABLE cpt_icd_crosswalk (
    cpt_code     VARCHAR(5)    NOT NULL,
    icd10_code   VARCHAR(10)   NOT NULL,
    is_valid     BOOLEAN       NOT NULL,
    policy_note  VARCHAR(200),
    CONSTRAINT pk_crosswalk PRIMARY KEY (cpt_code, icd10_code) ENABLE
);

-- ---------- Fact tables ------------------------------------------------------------------

-- One row per claim service line (837P). status lifecycle:
--   PENDING (pre-submit queue) -> SUBMITTED (awaiting 835) -> PAID | DENIED
CREATE OR REPLACE TABLE claims (
    claim_id           VARCHAR(12)    NOT NULL,
    patient_id         VARCHAR(10)    NOT NULL,
    payer_id           VARCHAR(20)    NOT NULL,
    provider_id        VARCHAR(10)    NOT NULL,
    coder_id           VARCHAR(10),
    cpt_code           VARCHAR(5)     NOT NULL,
    modifier           VARCHAR(2),
    icd10_code         VARCHAR(10)    NOT NULL,
    units              DECIMAL(4,0)   DEFAULT 1 NOT NULL,
    place_of_service   CHAR(2)        NOT NULL,     -- CMS POS: 11 office, 21 inpatient, 22 outpatient, 24 ASC, 81 lab
    amount             DECIMAL(12,2)  NOT NULL,     -- billed charge
    service_date       DATE           NOT NULL,
    submit_date        DATE,                        -- NULL while PENDING
    adjudication_date  DATE,                        -- 835 remittance date
    prior_auth_number  VARCHAR(15),
    status             VARCHAR(12)    NOT NULL,
    paid_amount        DECIMAL(12,2),
    risk_score         DECIMAL(5,2),                -- 0-100, written by denial_risk_scorer UDF
    CONSTRAINT pk_claims PRIMARY KEY (claim_id) ENABLE,
    CONSTRAINT fk_claims_patient  FOREIGN KEY (patient_id)  REFERENCES patients (patient_id)   DISABLE,
    CONSTRAINT fk_claims_payer    FOREIGN KEY (payer_id)    REFERENCES payers (payer_id)       DISABLE,
    CONSTRAINT fk_claims_provider FOREIGN KEY (provider_id) REFERENCES providers (provider_id) DISABLE,
    CONSTRAINT fk_claims_coder    FOREIGN KEY (coder_id)    REFERENCES coders (coder_id)       DISABLE
);

-- 835 denial detail (CAS segment) + appeal workflow
CREATE OR REPLACE TABLE denial_history (
    claim_id               VARCHAR(12)    NOT NULL,
    carc_code              VARCHAR(8)     NOT NULL,   -- group code + CARC, e.g. CO-197
    rarc_code              VARCHAR(8),                -- e.g. M62, N30, M76
    denial_date            DATE           NOT NULL,
    denied_amount          DECIMAL(12,2)  NOT NULL,
    appeal_deadline        DATE           NOT NULL,
    appeal_status          VARCHAR(12)    NOT NULL,   -- NOT_STARTED | IN_PROGRESS | WON | LOST | WRITTEN_OFF
    appeal_submitted_date  DATE,
    appeal_resolved_date   DATE,
    recovery_amount        DECIMAL(12,2)  DEFAULT 0,
    CONSTRAINT pk_denial_history PRIMARY KEY (claim_id) ENABLE,
    CONSTRAINT fk_denial_claim FOREIGN KEY (claim_id) REFERENCES claims (claim_id) DISABLE
);

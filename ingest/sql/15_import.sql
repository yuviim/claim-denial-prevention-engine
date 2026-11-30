-- =====================================================================================
-- FirstPass — file import (Integrations > Import data): 837P claims, 835 remittances, CSV extracts.
--
--   IMPORT_BATCHES     one row per loaded file: type, SHA-256 (duplicate guard), counts, who/when. No file content.
--   IMPORT_CLAIM_MAP   source claim number (CLM01 / CSV) + service line -> FirstPass claim_id; lets 835s find claims.
--   REMIT_ADJUSTMENTS  every 835 adjustment (group, CARC, amount, RARC) per claim line.
-- Patient names / DOB / addresses in the files are never stored: patients are matched by member ID.
-- Loaded by CLAIMS_SHIELD_IMPORTER via the local import service (ingest/ingest_service.py).
-- =====================================================================================
CREATE TABLE IF NOT EXISTS STARTER_KIT.IMPORT_BATCHES (
    batch_id       VARCHAR(40)   NOT NULL,
    file_name      VARCHAR(255)  NOT NULL,
    file_type      VARCHAR(12)   NOT NULL,      -- 837P | 835 | CSV_CLAIMS | CSV_REMITS
    file_sha256    CHAR(64)      NOT NULL,
    load_mode      VARCHAR(12),                 -- PENDING | SUBMITTED (claims)
    records_in     DECIMAL(10,0) NOT NULL,
    inserted       DECIMAL(10,0) NOT NULL,
    updated        DECIMAL(10,0) NOT NULL,
    skipped        DECIMAL(10,0) NOT NULL,
    denials        DECIMAL(10,0) DEFAULT 0 NOT NULL,
    warnings       DECIMAL(10,0) DEFAULT 0 NOT NULL,
    loaded_at      TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
    loaded_by      VARCHAR(60)   NOT NULL,
    duration_ms    DOUBLE,
    CONSTRAINT pk_import_batches PRIMARY KEY (batch_id) ENABLE
);

CREATE TABLE IF NOT EXISTS STARTER_KIT.IMPORT_CLAIM_MAP (
    source_ref   VARCHAR(40)  NOT NULL,         -- 837 CLM01 / CSV claim number (patient control number)
    line_no      DECIMAL(4,0) NOT NULL,
    claim_id     VARCHAR(12)  NOT NULL,
    batch_id     VARCHAR(40)  NOT NULL,
    CONSTRAINT pk_import_claim_map PRIMARY KEY (source_ref, line_no) ENABLE
);

CREATE TABLE IF NOT EXISTS STARTER_KIT.REMIT_ADJUSTMENTS (
    claim_id      VARCHAR(12)   NOT NULL,
    batch_id      VARCHAR(40)   NOT NULL,
    group_code    VARCHAR(2)    NOT NULL,       -- CO contractual | PR patient resp. | OA other | PI payer initiated
    carc          VARCHAR(8)    NOT NULL,
    amount        DECIMAL(12,2) NOT NULL,
    rarc          VARCHAR(8),
    remit_date    DATE
);

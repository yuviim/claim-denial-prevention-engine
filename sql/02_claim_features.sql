-- =====================================================================================
-- Claims Shield — feature engineering layer
--
-- Exasol has no MATERIALIZED VIEW object. The in-memory engine runs this view fast
-- enough to query live, so:
--   claim_features_v : the logical view, always current (used for scoring PENDING claims)
--   claim_features   : CTAS snapshot, frozen for reproducible model training (Brick 4).
--                      Refresh it by re-running the last statement.
--
-- Leakage note: provider_denial_rate_12m and payer_avg_denial_rate are computed over
-- outcomes, including the claim's own. Use a time-based train/test split in Brick 4
-- (train on service_date < go-live), or drop them and use the leak-free flags below.
-- =====================================================================================

OPEN SCHEMA STARTER_KIT;

CREATE OR REPLACE VIEW claim_features_v AS
WITH elig_match AS (
    -- coverage episode in force on the date of service for the payer billed
    SELECT c.claim_id,
           MAX(e.plan_type)            AS plan_type,
           MAX(e.copay)                AS copay,
           MAX(e.deductible_remaining) AS deductible_remaining
    FROM claims c
    JOIN eligibility e
      ON  e.patient_id = c.patient_id
      AND e.payer_id   = c.payer_id
      AND c.service_date BETWEEN e.effective_date AND COALESCE(e.term_date, DATE '9999-12-31')
    GROUP BY c.claim_id
)
SELECT
    -- identifiers / raw attributes
    c.claim_id, c.patient_id, c.payer_id, c.provider_id, c.coder_id,
    c.cpt_code, c.modifier, c.icd10_code, c.place_of_service, c.units,
    c.amount, c.service_date, c.submit_date, c.status,

    -- payer
    py.payer_type,
    py.filing_limit_days,
    py.avg_denial_rate                                               AS payer_avg_denial_rate,
    pr.auto_submit_threshold,
    pr.block_threshold,

    -- timely filing (CO-29)
    DAYS_BETWEEN(COALESCE(c.submit_date, CURRENT_DATE), c.service_date)                     AS days_to_submit,
    py.filing_limit_days - DAYS_BETWEEN(COALESCE(c.submit_date, CURRENT_DATE), c.service_date) AS days_left_to_filing_limit,
    CASE WHEN DAYS_BETWEEN(COALESCE(c.submit_date, CURRENT_DATE), c.service_date) > py.filing_limit_days
         THEN 1 ELSE 0 END                                           AS is_filing_late,

    -- prior authorization (CO-197)
    CASE WHEN pr.requires_prior_auth THEN 1 ELSE 0 END               AS requires_prior_auth,
    CASE WHEN c.prior_auth_number IS NOT NULL THEN 1 ELSE 0 END      AS has_prior_auth,
    CASE WHEN pr.requires_prior_auth AND c.prior_auth_number IS NULL THEN 1 ELSE 0 END AS is_pa_missing,

    -- coding accuracy (CO-11 / CO-50 / CO-16 / CO-4)
    CASE WHEN xw.is_valid THEN 1 ELSE 0 END                          AS is_dx_cpt_valid,
    CASE WHEN icd.is_billable AND (icd.termination_date IS NULL OR icd.termination_date >= c.service_date)
         THEN 0 ELSE 1 END                                           AS is_invalid_icd,
    CASE WHEN cpt.laterality_modifier_required THEN 1 ELSE 0 END     AS laterality_required,
    CASE WHEN cpt.laterality_modifier_required AND c.modifier IS NULL THEN 1 ELSE 0 END AS is_modifier_missing,
    CASE WHEN cpt.laterality_modifier_required
          AND c.icd10_code LIKE 'M17.1_'                                 -- ICD-10 6th char: 1 = right, 2 = left
          AND c.modifier <> DECODE(SUBSTR(c.icd10_code, 6, 1), '1', 'RT', '2', 'LT')
         THEN 1 ELSE 0 END                                           AS is_laterality_conflict,
    CASE WHEN c.cpt_code = '99215' THEN 1 ELSE 0 END                 AS is_em_level5,
    CASE WHEN c.cpt_code = '29881' AND c.icd10_code LIKE 'M17.%' THEN 1 ELSE 0 END AS is_low_value_procedure,

    -- eligibility (CO-27)
    CASE WHEN em.claim_id IS NULL THEN 1 ELSE 0 END                  AS is_eligibility_gap,
    em.plan_type, em.copay, em.deductible_remaining,

    -- provider / coder
    pv.specialty,
    pv.denial_rate_12m                                               AS provider_denial_rate_12m,
    cd.credential                                                    AS coder_credential,
    cd.years_experience                                              AS coder_years_experience,
    cd.error_rate                                                    AS coder_error_rate,

    -- financial / patient / temporal
    LN(c.amount)                                                     AS log_amount,
    CASE WHEN c.amount > 5000 THEN 1 ELSE 0 END                      AS is_high_dollar,
    YEARS_BETWEEN(c.service_date, pt.dob)                            AS patient_age,
    MONTH(c.service_date)                                            AS service_month,
    TO_NUMBER(TO_CHAR(c.service_date, 'D'))                          AS service_dow,

    -- labels (NULL for PENDING / SUBMITTED claims)
    CASE c.status WHEN 'DENIED' THEN 1 WHEN 'PAID' THEN 0 END        AS is_denied,
    dh.carc_code                                                     AS denial_carc
FROM claims c
JOIN payers            py  ON py.payer_id = c.payer_id
LEFT JOIN payer_rules  pr  ON pr.payer_id = c.payer_id AND pr.cpt_code = c.cpt_code
LEFT JOIN cpt_icd_crosswalk xw ON xw.cpt_code = c.cpt_code AND xw.icd10_code = c.icd10_code
LEFT JOIN code_reference icd ON icd.code = c.icd10_code AND icd.code_system = 'ICD-10-CM'
LEFT JOIN code_reference cpt ON cpt.code = c.cpt_code   AND cpt.code_system = 'CPT'
LEFT JOIN elig_match   em  ON em.claim_id = c.claim_id
LEFT JOIN providers    pv  ON pv.provider_id = c.provider_id
LEFT JOIN coders       cd  ON cd.coder_id = c.coder_id
LEFT JOIN patients     pt  ON pt.patient_id = c.patient_id
LEFT JOIN denial_history dh ON dh.claim_id = c.claim_id;

-- Training snapshot ("materialized" view). Re-run to refresh.
CREATE OR REPLACE TABLE claim_features AS SELECT * FROM claim_features_v;

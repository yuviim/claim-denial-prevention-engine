-- Facts for the appeal letter prompt. NO patient identifiers (no name, DOB, MRN, member ID):
-- those are filled into placeholders locally by the app, never sent to the LLM.
WITH anchor AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.claims),
-- Win probability: decided appeals for payer x CARC, smoothed (m = 5) toward the CARC-wide rate
carc_prior AS (
    SELECT carc_code,
           CAST(SUM(CASE WHEN appeal_status = 'WON' THEN 1 ELSE 0 END) + 1 AS DOUBLE)
             / (SUM(CASE WHEN appeal_status IN ('WON', 'LOST') THEN 1 ELSE 0 END) + 2) AS p_carc
    FROM STARTER_KIT.denial_history GROUP BY carc_code
),
payer_carc AS (
    SELECT c.payer_id, d.carc_code,
           SUM(CASE WHEN d.appeal_status = 'WON' THEN 1 ELSE 0 END) AS won,
           SUM(CASE WHEN d.appeal_status IN ('WON', 'LOST') THEN 1 ELSE 0 END) AS decided
    FROM STARTER_KIT.denial_history d JOIN STARTER_KIT.claims c ON c.claim_id = d.claim_id
    GROUP BY c.payer_id, d.carc_code
),
-- Share of the denied charge recovered when this payer overturns (allowed amount / billed)
payer_ratio AS (
    SELECT c.payer_id, SUM(d.recovery_amount) / NULLIF(SUM(d.denied_amount), 0) AS recovery_ratio
    FROM STARTER_KIT.denial_history d JOIN STARTER_KIT.claims c ON c.claim_id = d.claim_id
    WHERE d.appeal_status = 'WON' GROUP BY c.payer_id
),
open_denials AS (
    SELECT d.claim_id, d.carc_code, d.rarc_code, d.denial_date, d.appeal_deadline, d.appeal_status,
           d.appeal_submitted_date, CAST(d.denied_amount AS DOUBLE) AS denied_amount,
           c.payer_id, c.cpt_code, c.icd10_code, c.coder_id, c.service_date,
           DAYS_BETWEEN(d.appeal_deadline, a.as_of) AS days_left,
           (COALESCE(pc.won, 0) + 5 * cp.p_carc) / (COALESCE(pc.decided, 0) + 5) AS p_win,
           COALESCE(pc.won, 0) AS hist_won, COALESCE(pc.decided, 0) AS hist_decided, cp.p_carc,
           COALESCE(pr.recovery_ratio, 0.45) AS recovery_ratio
    FROM STARTER_KIT.denial_history d
    JOIN STARTER_KIT.claims c ON c.claim_id = d.claim_id
    CROSS JOIN anchor a
    JOIN carc_prior cp ON cp.carc_code = d.carc_code
    LEFT JOIN payer_carc pc ON pc.payer_id = c.payer_id AND pc.carc_code = d.carc_code
    LEFT JOIN payer_ratio pr ON pr.payer_id = c.payer_id
    WHERE d.appeal_status IN ('NOT_STARTED', 'IN_PROGRESS')
)
SELECT o.claim_id AS CLAIM_ID, o.appeal_status AS APPEAL_STATUS, py.name AS PAYER, py.payer_type AS PAYER_TYPE,
       py.appeal_window_days AS APPEAL_WINDOW_DAYS, TO_CHAR(o.service_date, 'YYYY-MM-DD') AS DATE_OF_SERVICE,
       o.cpt_code AS CPT, cpt.description AS CPT_DESC, c.modifier AS MODIFIER, o.icd10_code AS ICD,
       icd.description AS ICD_DESC, c.place_of_service AS POS, c.units AS UNITS, o.denied_amount AS BILLED_AMOUNT,
       c.prior_auth_number AS PRIOR_AUTH_NUMBER, pv.name AS PROVIDER, pv.npi AS PROVIDER_NPI, pv.specialty AS SPECIALTY,
       o.carc_code AS CARC, cr.description AS CARC_DESC, cr.category AS CARC_CATEGORY, o.rarc_code AS RARC,
       TO_CHAR(o.denial_date, 'YYYY-MM-DD') AS DENIAL_DATE, TO_CHAR(o.appeal_deadline, 'YYYY-MM-DD') AS DEADLINE,
       o.days_left AS DAYS_LEFT, CAST(o.p_win AS DOUBLE) AS P_WIN, o.hist_won AS HIST_WON,
       o.hist_decided AS HIST_DECIDED, CAST(o.p_carc AS DOUBLE) AS P_CARC,
       CAST(o.recovery_ratio AS DOUBLE) AS RECOVERY_RATIO,
       CAST(o.p_win * o.denied_amount * o.recovery_ratio AS DOUBLE) AS EXPECTED_RECOVERY,
       TO_CHAR(c.submit_date, 'YYYY-MM-DD') AS SUBMIT_DATE, py.filing_limit_days AS FILING_LIMIT_DAYS,
       STARTER_KIT.coding_accuracy_checker(c.cpt_code, c.icd10_code, c.modifier, c.service_date, pv.specialty,
                                           cd.credential, cd.error_rate, cd.years_experience) AS CODING_CHECK
FROM open_denials o
JOIN STARTER_KIT.claims c ON c.claim_id = o.claim_id
JOIN STARTER_KIT.payers py ON py.payer_id = o.payer_id
JOIN STARTER_KIT.providers pv ON pv.provider_id = c.provider_id
LEFT JOIN STARTER_KIT.coders cd ON cd.coder_id = c.coder_id
LEFT JOIN STARTER_KIT.carc_reference cr ON cr.carc_code = o.carc_code
LEFT JOIN STARTER_KIT.code_reference cpt ON cpt.code = c.cpt_code AND cpt.code_system = 'CPT'
LEFT JOIN STARTER_KIT.code_reference icd ON icd.code = c.icd10_code AND icd.code_system = 'ICD-10-CM'
WHERE o.claim_id = {claim_id!s}

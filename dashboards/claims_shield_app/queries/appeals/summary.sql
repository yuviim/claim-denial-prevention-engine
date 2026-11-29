-- One row: appeals position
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
),
decided AS (
    SELECT SUM(CASE WHEN appeal_status = 'WON' THEN 1 ELSE 0 END) AS won,
           SUM(CASE WHEN appeal_status IN ('WON', 'LOST') THEN 1 ELSE 0 END) AS decided,
           CAST(SUM(recovery_amount) AS DOUBLE) AS recovered
    FROM STARTER_KIT.denial_history d CROSS JOIN anchor a
    WHERE d.appeal_resolved_date > ADD_DAYS(a.as_of, -365)
)
SELECT SUM(CASE WHEN o.appeal_status = 'NOT_STARTED' THEN 1 ELSE 0 END) AS TO_APPEAL,
       CAST(SUM(CASE WHEN o.appeal_status = 'NOT_STARTED' THEN o.denied_amount ELSE 0 END) AS DOUBLE) AS TO_APPEAL_AMT,
       CAST(SUM(CASE WHEN o.appeal_status = 'NOT_STARTED' THEN o.p_win * o.denied_amount * o.recovery_ratio ELSE 0 END)
            AS DOUBLE) AS EXPECTED_RECOVERY,
       SUM(CASE WHEN o.appeal_status = 'NOT_STARTED' AND o.days_left BETWEEN 0 AND 14 THEN 1 ELSE 0 END) AS DUE_14D,
       SUM(CASE WHEN o.appeal_status = 'NOT_STARTED' AND o.days_left < 0 THEN 1 ELSE 0 END) AS OVERDUE,
       SUM(CASE WHEN o.appeal_status = 'IN_PROGRESS' THEN 1 ELSE 0 END) AS IN_PROGRESS,
       CAST(SUM(CASE WHEN o.appeal_status = 'IN_PROGRESS' THEN o.denied_amount ELSE 0 END) AS DOUBLE) AS IN_PROGRESS_AMT,
       MAX(dd.won) AS WON_12M, MAX(dd.decided) AS DECIDED_12M, MAX(dd.recovered) AS RECOVERED_12M
FROM open_denials o CROSS JOIN decided dd
WHERE ({payer!s} IS NULL OR o.payer_id = {payer!s})

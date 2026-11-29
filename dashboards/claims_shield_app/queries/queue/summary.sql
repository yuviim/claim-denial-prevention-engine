-- One row: queue by route + what Shield users did today
WITH q AS (
    SELECT c.amount, s.recommended_action
    FROM STARTER_KIT.claims c LEFT JOIN STARTER_KIT.claim_scores s ON s.claim_id = c.claim_id
    WHERE c.status = 'PENDING'
      AND ({payer!s} IS NULL OR c.payer_id = {payer!s})
      AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
),
today AS (
    SELECT a.action_type, a.field_changed, c.amount
    FROM STARTER_KIT.claim_actions a JOIN STARTER_KIT.claims c ON c.claim_id = a.claim_id
    WHERE a.created_at >= TRUNC(CURRENT_TIMESTAMP)
      AND ({payer!s} IS NULL OR c.payer_id = {payer!s})
      AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
)
SELECT
    SUM(CASE WHEN recommended_action = 'BLOCK' THEN 1 ELSE 0 END)                              AS BLOCK_N,
    CAST(SUM(CASE WHEN recommended_action = 'BLOCK' THEN amount ELSE 0 END) AS DOUBLE)          AS BLOCK_AMT,
    SUM(CASE WHEN recommended_action = 'REVIEW' THEN 1 ELSE 0 END)                             AS REVIEW_N,
    CAST(SUM(CASE WHEN recommended_action = 'REVIEW' THEN amount ELSE 0 END) AS DOUBLE)         AS REVIEW_AMT,
    SUM(CASE WHEN recommended_action = 'AUTO_SUBMIT' THEN 1 ELSE 0 END)                        AS AUTO_N,
    CAST(SUM(CASE WHEN recommended_action = 'AUTO_SUBMIT' THEN amount ELSE 0 END) AS DOUBLE)    AS AUTO_AMT,
    (SELECT COUNT(*) FROM today WHERE field_changed = 'status')                                AS SUBMITTED_TODAY,
    (SELECT CAST(COALESCE(SUM(amount), 0) AS DOUBLE) FROM today WHERE field_changed = 'status') AS SUBMITTED_AMT,
    (SELECT COUNT(*) FROM today WHERE action_type LIKE 'FIX%')                                 AS FIXES_TODAY,
    (SELECT COUNT(*) FROM today WHERE action_type = 'HOLD')                                    AS HOLDS_TODAY
FROM q

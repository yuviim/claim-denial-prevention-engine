-- Root-cause hierarchy for one era: category > CARC > payer
WITH anchor AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.claims),
w AS (SELECT TO_DATE({go_live!s}, 'YYYY-MM-DD') AS gl, ADD_DAYS(as_of, -30) AS post_end FROM anchor),
-- matched: a pre window of the same length as the post window; full: all history before go-live
win AS (SELECT gl, post_end,
               CASE WHEN {window!s} = 'full' THEN DATE '1900-01-01'
                    ELSE ADD_DAYS(gl, -DAYS_BETWEEN(post_end, gl)) END AS pre_start
        FROM w),
adj AS (
    SELECT c.claim_id, c.status, c.amount, c.payer_id, c.provider_id, c.coder_id, c.service_date,
           CASE WHEN c.service_date >= win.gl AND c.service_date <= win.post_end THEN 'POST'
                WHEN c.service_date >= win.pre_start AND c.service_date < win.gl THEN 'PRE' END AS era
    FROM STARTER_KIT.claims c CROSS JOIN win
    WHERE c.status IN ('PAID', 'DENIED')
      AND ({payer!s} IS NULL OR c.payer_id = {payer!s})
)
SELECT COALESCE(r.category, 'Other') AS CATEGORY, d.carc_code AS CARC,
       COALESCE(r.description, d.carc_code) AS DESCRIPTION, COALESCE(r.shield_check, '-') AS SHIELD_CHECK,
       py.name AS PAYER, COUNT(*) AS DENIALS, CAST(SUM(d.denied_amount) AS DOUBLE) AS DENIED_AMT,
       CAST(SUM(d.recovery_amount) AS DOUBLE) AS RECOVERED
FROM adj a
JOIN STARTER_KIT.denial_history d ON d.claim_id = a.claim_id
JOIN STARTER_KIT.payers py ON py.payer_id = a.payer_id
LEFT JOIN STARTER_KIT.carc_reference r ON r.carc_code = d.carc_code
WHERE a.era = {era!s}
GROUP BY COALESCE(r.category, 'Other'), d.carc_code, COALESCE(r.description, d.carc_code),
         COALESCE(r.shield_check, '-'), py.name

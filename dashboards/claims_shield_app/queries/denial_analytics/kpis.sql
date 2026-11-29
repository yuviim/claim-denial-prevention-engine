-- Before vs after go-live (by date of service; claims < 30 days old excluded as not yet adjudicated)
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
SELECT a.era AS ERA, COUNT(*) AS CLAIMS,
       SUM(CASE WHEN a.status = 'DENIED' THEN 1 ELSE 0 END) AS DENIED,
       CAST(SUM(CASE WHEN a.status = 'DENIED' THEN a.amount ELSE 0 END) AS DOUBLE) AS DENIED_AMT,
       CAST(SUM(COALESCE(d.recovery_amount, 0)) AS DOUBLE) AS RECOVERED,
       CAST(SUM(CASE WHEN d.appeal_status = 'WRITTEN_OFF' THEN d.denied_amount ELSE 0 END) AS DOUBLE) AS WRITTEN_OFF,
       SUM(CASE WHEN d.appeal_status IN ('NOT_STARTED', 'IN_PROGRESS') THEN 1 ELSE 0 END) AS OPEN_APPEALS,
       TO_CHAR(MIN(a.service_date), 'YYYY-MM-DD') AS FIRST_DOS, TO_CHAR(MAX(a.service_date), 'YYYY-MM-DD') AS LAST_DOS,
       DAYS_BETWEEN(MAX(a.service_date), MIN(a.service_date)) + 1 AS SPAN_DAYS
FROM adj a LEFT JOIN STARTER_KIT.denial_history d ON d.claim_id = a.claim_id
WHERE a.era IS NOT NULL
GROUP BY a.era

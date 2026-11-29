-- One row: denial KPIs for the selected period vs the prior period of equal length,
-- plus the before/after go-live comparison. Anchored on the latest adjudication date
-- in the data (stable demo), not CURRENT_DATE.
WITH anchor AS (
    SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.claims
),
adj AS (
    SELECT c.status, c.amount, c.paid_amount, c.service_date,
           CASE WHEN c.adjudication_date >  ADD_DAYS(a.as_of, -{days!d})     THEN 'CUR'
                WHEN c.adjudication_date >  ADD_DAYS(a.as_of, -2 * {days!d}) THEN 'PRIOR' END AS period
    FROM STARTER_KIT.claims c CROSS JOIN anchor a
    WHERE c.status IN ('PAID', 'DENIED')
      AND ({payer!s} IS NULL OR c.payer_id = {payer!s})
      AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
)
SELECT
    (SELECT TO_CHAR(as_of, 'YYYY-MM-DD') FROM anchor)                                       AS AS_OF,
    SUM(CASE WHEN period = 'CUR' THEN 1 ELSE 0 END)                                         AS CLAIMS_CUR,
    SUM(CASE WHEN period = 'CUR' AND status = 'DENIED' THEN 1 ELSE 0 END)                   AS DENIED_CUR,
    SUM(CASE WHEN period = 'PRIOR' THEN 1 ELSE 0 END)                                       AS CLAIMS_PRIOR,
    SUM(CASE WHEN period = 'PRIOR' AND status = 'DENIED' THEN 1 ELSE 0 END)                 AS DENIED_PRIOR,
    CAST(SUM(CASE WHEN period = 'CUR'   AND status = 'DENIED' THEN amount ELSE 0 END) AS DOUBLE) AS DENIED_AMT_CUR,
    CAST(SUM(CASE WHEN period = 'PRIOR' AND status = 'DENIED' THEN amount ELSE 0 END) AS DOUBLE) AS DENIED_AMT_PRIOR,
    SUM(CASE WHEN service_date <  TO_DATE({go_live!s}, 'YYYY-MM-DD') THEN 1 ELSE 0 END)     AS PRE_CLAIMS,
    SUM(CASE WHEN service_date <  TO_DATE({go_live!s}, 'YYYY-MM-DD') AND status = 'DENIED' THEN 1 ELSE 0 END) AS PRE_DENIED,
    SUM(CASE WHEN service_date >= TO_DATE({go_live!s}, 'YYYY-MM-DD') THEN 1 ELSE 0 END)     AS POST_CLAIMS,
    SUM(CASE WHEN service_date >= TO_DATE({go_live!s}, 'YYYY-MM-DD') AND status = 'DENIED' THEN 1 ELSE 0 END) AS POST_DENIED,
    CAST(SUM(CASE WHEN service_date >= TO_DATE({go_live!s}, 'YYYY-MM-DD') THEN amount ELSE 0 END) AS DOUBLE) AS POST_BILLED
FROM adj

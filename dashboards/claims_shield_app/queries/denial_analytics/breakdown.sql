-- Denial rate before vs after by payer | specialty | coder (aggregate only; coder shown by ID)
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
SELECT x.dim_key AS DIM_KEY, MAX(x.extra) AS EXTRA,
       SUM(CASE WHEN x.era = 'PRE' THEN 1 ELSE 0 END) AS PRE_CLAIMS,
       SUM(CASE WHEN x.era = 'PRE' AND x.status = 'DENIED' THEN 1 ELSE 0 END) AS PRE_DENIED,
       SUM(CASE WHEN x.era = 'POST' THEN 1 ELSE 0 END) AS POST_CLAIMS,
       SUM(CASE WHEN x.era = 'POST' AND x.status = 'DENIED' THEN 1 ELSE 0 END) AS POST_DENIED,
       CAST(SUM(CASE WHEN x.era = 'POST' AND x.status = 'DENIED' THEN x.amount ELSE 0 END) AS DOUBLE) AS POST_DENIED_AMT
FROM (
    SELECT a.era, a.status, a.amount,
           CASE {dim!s} WHEN 'payer' THEN py.name WHEN 'specialty' THEN pv.specialty ELSE a.coder_id END AS dim_key,
           CASE {dim!s} WHEN 'coder' THEN cd.credential || ' - ' || TO_CHAR(cd.years_experience) || ' yrs - audit errors '
                                          || TO_CHAR(ROUND(cd.error_rate * 100, 1)) || '%' END AS extra
    FROM adj a
    JOIN STARTER_KIT.payers py ON py.payer_id = a.payer_id
    JOIN STARTER_KIT.providers pv ON pv.provider_id = a.provider_id
    LEFT JOIN STARTER_KIT.coders cd ON cd.coder_id = a.coder_id
    WHERE a.era IS NOT NULL
) x
GROUP BY x.dim_key

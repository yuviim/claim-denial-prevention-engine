-- Monthly denial rate by month of service. Claims < 30 days old are excluded because most
-- are not adjudicated yet, which would bias the latest month.
WITH anchor AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.claims),
m AS (
    SELECT TRUNC(c.service_date, 'MM') AS month_start, c.status
    FROM STARTER_KIT.claims c CROSS JOIN anchor a
    WHERE c.status IN ('PAID', 'DENIED')
      AND c.service_date <= ADD_DAYS(a.as_of, -30)
      AND ({payer!s} IS NULL OR c.payer_id = {payer!s})
      AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
)
SELECT TO_CHAR(month_start, 'YYYY-MM-DD') AS MONTH_START,
       COUNT(*) AS CLAIMS,
       SUM(CASE WHEN status = 'DENIED' THEN 1 ELSE 0 END) AS DENIED,
       CAST(AVG(CASE WHEN status = 'DENIED' THEN 1.0 ELSE 0.0 END) AS DOUBLE) AS DENIAL_RATE
FROM m
GROUP BY month_start
ORDER BY month_start

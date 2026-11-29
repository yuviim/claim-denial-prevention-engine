-- Calibration on recent adjudicated claims: predicted P(denial) vs observed denial rate, by score decile
WITH a AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.CLAIMS),
s AS (
    SELECT CAST(sc.risk_score AS DOUBLE) / 100 AS p, CASE WHEN c.status = 'DENIED' THEN 1 ELSE 0 END AS y
    FROM STARTER_KIT.CLAIMS c JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = c.claim_id CROSS JOIN a
    WHERE c.status IN ('PAID', 'DENIED') AND c.service_date >= ADD_DAYS(a.as_of, -{days!d})
),
b AS (SELECT p, y, NTILE(10) OVER (ORDER BY p) AS decile FROM s)
SELECT decile AS DECILE, COUNT(*) AS CLAIMS, CAST(AVG(p) AS DOUBLE) AS PREDICTED, CAST(AVG(y) AS DOUBLE) AS OBSERVED
FROM b GROUP BY decile ORDER BY decile

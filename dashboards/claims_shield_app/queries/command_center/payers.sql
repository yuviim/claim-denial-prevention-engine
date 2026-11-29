-- Denial rate by payer, current vs prior period (payer filter is NOT applied here:
-- the chart highlights the selected payer against the others instead)
WITH anchor AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.claims),
adj AS (
    SELECT c.payer_id, c.status,
           CASE WHEN c.adjudication_date >  ADD_DAYS(a.as_of, -{days!d})     THEN 'CUR'
                WHEN c.adjudication_date >  ADD_DAYS(a.as_of, -2 * {days!d}) THEN 'PRIOR' END AS period
    FROM STARTER_KIT.claims c CROSS JOIN anchor a
    WHERE c.status IN ('PAID', 'DENIED')
      AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
)
SELECT p.payer_id AS PAYER_ID, p.name AS PAYER_NAME,
       SUM(CASE WHEN period = 'CUR' THEN 1 ELSE 0 END) AS CLAIMS,
       SUM(CASE WHEN period = 'CUR' AND status = 'DENIED' THEN 1 ELSE 0 END) AS DENIED,
       CAST(SUM(CASE WHEN period = 'CUR' AND status = 'DENIED' THEN 1 ELSE 0 END) AS DOUBLE)
           / NULLIF(SUM(CASE WHEN period = 'CUR' THEN 1 ELSE 0 END), 0) AS DENIAL_RATE,
       CAST(SUM(CASE WHEN period = 'PRIOR' AND status = 'DENIED' THEN 1 ELSE 0 END) AS DOUBLE)
           / NULLIF(SUM(CASE WHEN period = 'PRIOR' THEN 1 ELSE 0 END), 0) AS PRIOR_RATE
FROM STARTER_KIT.payers p
LEFT JOIN adj ON adj.payer_id = p.payer_id
GROUP BY p.payer_id, p.name
ORDER BY DENIAL_RATE DESC NULLS LAST

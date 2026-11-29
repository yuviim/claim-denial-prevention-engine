-- Denial reasons (CARC) in the selected period, by denial date
WITH anchor AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.claims)
SELECT d.carc_code AS CARC,
       COALESCE(r.category, 'Other') AS CATEGORY,
       COALESCE(r.description, d.carc_code) AS DESCRIPTION,
       COUNT(*) AS DENIALS,
       CAST(SUM(d.denied_amount) AS DOUBLE) AS DENIED_AMT,
       CAST(SUM(d.recovery_amount) AS DOUBLE) AS RECOVERED_AMT,
       CAST(COUNT(*) AS DOUBLE) / SUM(COUNT(*)) OVER () AS SHARE
FROM STARTER_KIT.denial_history d
JOIN STARTER_KIT.claims c ON c.claim_id = d.claim_id
CROSS JOIN anchor a
LEFT JOIN STARTER_KIT.carc_reference r ON r.carc_code = d.carc_code
WHERE d.denial_date > ADD_DAYS(a.as_of, -{days!d})
  AND ({payer!s} IS NULL OR c.payer_id = {payer!s})
  AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
GROUP BY d.carc_code, r.category, r.description
ORDER BY DENIALS DESC

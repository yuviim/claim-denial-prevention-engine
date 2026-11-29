-- Pending claims by payer x days since service: lets the screen preview a filing-limit change exactly.
-- days_to_submit inline (same formula as claim_features_v) - reading the feature view cost ~4 s at 10M claims.
SELECT payer_id AS PAYER_ID,
       CAST(DAYS_BETWEEN(COALESCE(submit_date, CURRENT_DATE), service_date) AS DECIMAL(6,0)) AS DAYS,
       COUNT(*) AS N, SUM(amount) AS AMT
FROM STARTER_KIT.CLAIMS
WHERE status = 'PENDING'
GROUP BY payer_id, CAST(DAYS_BETWEEN(COALESCE(submit_date, CURRENT_DATE), service_date) AS DECIMAL(6,0))

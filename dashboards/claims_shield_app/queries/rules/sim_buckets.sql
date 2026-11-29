-- What-if input for one payer: claims bucketed by CPT x integer risk score x guardrail x outcome.
-- PENDING = current queue; HIST = adjudicated claims serviced since go-live (out-of-sample backtest).
-- Routing is a pure function of (score, thresholds, guardrail), so the screen can re-route any proposal
-- exactly without re-running the models. GUARD uses the current guardrail settings.
WITH st AS (
    SELECT MAX(CASE WHEN setting_key = 'pa_guardrail_prob' THEN CAST(setting_value AS DOUBLE) END) AS pa_thr,
           MAX(CASE WHEN setting_key = 'coding_fail_guardrail' THEN setting_value END) AS cf
    FROM STARTER_KIT.SHIELD_SETTINGS
)
SELECT c.cpt_code AS CPT,
       CASE WHEN c.status = 'PENDING' THEN 'PENDING' ELSE 'HIST' END AS SEG,
       CAST(FLOOR(sc.risk_score) AS DECIMAL(3,0)) AS SCORE,
       CASE WHEN (st.cf = 'ON' AND sc.coding_verdict = 'FAIL')
              OR (sc.pa_probability >= st.pa_thr AND c.prior_auth_number IS NULL) THEN 1 ELSE 0 END AS GUARD,
       CASE WHEN c.status = 'DENIED' THEN 1 ELSE 0 END AS IS_DENIED,
       COUNT(*) AS N, SUM(c.amount) AS AMT
FROM STARTER_KIT.CLAIMS c
JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = c.claim_id
CROSS JOIN st
WHERE c.payer_id = {payer!s}
  AND (c.status = 'PENDING'
       OR (c.status IN ('PAID', 'DENIED') AND c.service_date >= TO_DATE({go_live!s}, 'YYYY-MM-DD')))
GROUP BY c.cpt_code, CASE WHEN c.status = 'PENDING' THEN 'PENDING' ELSE 'HIST' END,
         CAST(FLOOR(sc.risk_score) AS DECIMAL(3,0)),
         CASE WHEN (st.cf = 'ON' AND sc.coding_verdict = 'FAIL')
                OR (sc.pa_probability >= st.pa_thr AND c.prior_auth_number IS NULL) THEN 1 ELSE 0 END,
         CASE WHEN c.status = 'DENIED' THEN 1 ELSE 0 END

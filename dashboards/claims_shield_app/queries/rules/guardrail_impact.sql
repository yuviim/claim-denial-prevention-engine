-- Pending claims the model would auto-submit (score below the payer x CPT auto threshold), and how many of
-- them each guardrail holds back to REVIEW - current settings vs the proposed {pa_thr} / {cf}
WITH st AS (
    SELECT MAX(CASE WHEN setting_key = 'pa_guardrail_prob' THEN CAST(setting_value AS DOUBLE) END) AS pa_thr,
           MAX(CASE WHEN setting_key = 'coding_fail_guardrail' THEN setting_value END) AS cf
    FROM STARTER_KIT.SHIELD_SETTINGS
),
m AS (
    SELECT c.amount, sc.coding_verdict, sc.pa_probability, c.prior_auth_number
    FROM STARTER_KIT.CLAIMS c
    JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = c.claim_id
    JOIN STARTER_KIT.PAYER_RULES pr ON pr.payer_id = c.payer_id AND pr.cpt_code = c.cpt_code
    WHERE c.status = 'PENDING' AND sc.risk_score < pr.auto_submit_threshold
)
SELECT MAX(st.pa_thr) AS CUR_PA, MAX(st.cf) AS CUR_CF, COUNT(*) AS MODEL_AUTO,
       SUM(CASE WHEN (st.cf = 'ON' AND m.coding_verdict = 'FAIL')
                  OR (m.pa_probability >= st.pa_thr AND m.prior_auth_number IS NULL) THEN 1 ELSE 0 END) AS HELD_NOW,
       SUM(CASE WHEN ({cf!s} = 'ON' AND m.coding_verdict = 'FAIL')
                  OR (m.pa_probability >= {pa_thr!f} AND m.prior_auth_number IS NULL) THEN 1 ELSE 0 END) AS HELD_NEW,
       SUM(CASE WHEN m.coding_verdict = 'FAIL' THEN 1 ELSE 0 END) AS CODING_FAILS,
       SUM(CASE WHEN m.pa_probability >= {pa_thr!f} AND m.prior_auth_number IS NULL THEN 1 ELSE 0 END) AS PA_HELD_NEW
FROM m CROSS JOIN st

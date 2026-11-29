"""
Ask Shield example questions with pre-validated SQL. They run through the same read-only Exasol MCP
server (user CLAIMS_SHIELD_ASK) as Claude's queries, so they work with no Anthropic API key.
Chart hints: (type, x, y) with type in bar | line | table.
"""
EXAMPLES = [
    {"q": "What is the denial rate by payer over the last 90 days?", "chart": ("bar", "PAYER", "DENIAL_RATE_PCT"),
     "sql": """WITH a AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.CLAIMS)
SELECT p.name AS payer, COUNT(*) AS claims,
       SUM(CASE WHEN c.status = 'DENIED' THEN 1 ELSE 0 END) AS denied,
       ROUND(100.0 * SUM(CASE WHEN c.status = 'DENIED' THEN 1 ELSE 0 END) / COUNT(*), 2) AS denial_rate_pct
FROM STARTER_KIT.CLAIMS c JOIN STARTER_KIT.PAYERS p ON p.payer_id = c.payer_id CROSS JOIN a
WHERE c.status IN ('PAID', 'DENIED') AND c.adjudication_date > ADD_DAYS(a.as_of, -90)
GROUP BY p.name ORDER BY denial_rate_pct DESC"""},
    {"q": "How did the monthly denial rate change around the FirstPass go-live?",
     "chart": ("line", "SERVICE_MONTH", "DENIAL_RATE_PCT"),
     "sql": """WITH a AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.CLAIMS)
SELECT TO_CHAR(TRUNC(c.service_date, 'MM'), 'YYYY-MM') AS service_month, COUNT(*) AS claims,
       ROUND(100.0 * SUM(CASE WHEN c.status = 'DENIED' THEN 1 ELSE 0 END) / COUNT(*), 2) AS denial_rate_pct
FROM STARTER_KIT.CLAIMS c CROSS JOIN a
WHERE c.status IN ('PAID', 'DENIED') AND c.service_date <= ADD_DAYS(a.as_of, -30)
GROUP BY TO_CHAR(TRUNC(c.service_date, 'MM'), 'YYYY-MM') ORDER BY service_month"""},
    {"q": "Which CPT codes lost the most denied dollars since go-live?", "chart": ("bar", "CPT", "DENIED_DOLLARS"),
     "sql": """SELECT c.cpt_code AS cpt, MAX(r.description) AS description, COUNT(*) AS denials,
       ROUND(SUM(d.denied_amount), 0) AS denied_dollars
FROM STARTER_KIT.DENIAL_HISTORY d
JOIN STARTER_KIT.CLAIMS c ON c.claim_id = d.claim_id
LEFT JOIN STARTER_KIT.CODE_REFERENCE r ON r.code = c.cpt_code AND r.code_system = 'CPT'
WHERE c.service_date >= DATE '2026-05-31'
GROUP BY c.cpt_code ORDER BY denied_dollars DESC LIMIT 10"""},
    {"q": "Which coders have the highest coding-related denial rate?", "chart": ("bar", "CODER_ID", "CODING_DENIAL_RATE_PCT"),
     "sql": """SELECT c.coder_id, MAX(cd.credential) AS credential, COUNT(*) AS adjudicated,
       SUM(CASE WHEN d.carc_code IN ('CO-11', 'CO-4') OR (d.carc_code = 'CO-16' AND d.rarc_code = 'M76')
                THEN 1 ELSE 0 END) AS coding_denials,
       ROUND(100.0 * SUM(CASE WHEN d.carc_code IN ('CO-11', 'CO-4') OR (d.carc_code = 'CO-16' AND d.rarc_code = 'M76')
                THEN 1 ELSE 0 END) / COUNT(*), 2) AS coding_denial_rate_pct
FROM STARTER_KIT.CLAIMS c
JOIN STARTER_KIT.CODERS cd ON cd.coder_id = c.coder_id
LEFT JOIN STARTER_KIT.DENIAL_HISTORY d ON d.claim_id = c.claim_id
WHERE c.status IN ('PAID', 'DENIED')
GROUP BY c.coder_id HAVING COUNT(*) >= 200
ORDER BY coding_denial_rate_pct DESC LIMIT 10"""},
    {"q": "What is blocking the pre-submit queue right now?", "chart": ("bar", "TOP_RISK_FACTOR", "CLAIMS"),
     "sql": """SELECT JSON_VALUE(top_factors, '$[0].label') AS top_risk_factor, COUNT(*) AS claims,
       ROUND(SUM(amount), 0) AS billed_dollars, ROUND(AVG(risk_score), 1) AS avg_risk
FROM STARTER_KIT.V_PRESUBMIT_QUEUE
WHERE recommended_action IN ('BLOCK', 'REVIEW')
GROUP BY JSON_VALUE(top_factors, '$[0].label') ORDER BY claims DESC"""},
    {"q": "Which denial reasons are we most likely to win on appeal?", "chart": ("bar", "CARC", "WIN_RATE_PCT"),
     "sql": """SELECT d.carc_code AS carc, MAX(r.category) AS category,
       SUM(CASE WHEN d.appeal_status IN ('WON', 'LOST') THEN 1 ELSE 0 END) AS decided,
       ROUND(100.0 * SUM(CASE WHEN d.appeal_status = 'WON' THEN 1 ELSE 0 END)
             / NULLIF(SUM(CASE WHEN d.appeal_status IN ('WON', 'LOST') THEN 1 ELSE 0 END), 0), 1) AS win_rate_pct,
       ROUND(SUM(d.recovery_amount), 0) AS recovered_dollars
FROM STARTER_KIT.DENIAL_HISTORY d LEFT JOIN STARTER_KIT.CARC_REFERENCE r ON r.carc_code = d.carc_code
GROUP BY d.carc_code ORDER BY win_rate_pct DESC"""},
    {"q": "How many days does each specialty take from service to submission?",
     "chart": ("bar", "SPECIALTY", "AVG_DAYS_TO_SUBMIT"),
     "sql": """SELECT pv.specialty, COUNT(*) AS claims,
       ROUND(AVG(DAYS_BETWEEN(c.submit_date, c.service_date)), 1) AS avg_days_to_submit,
       ROUND(MAX(DAYS_BETWEEN(c.submit_date, c.service_date)), 0) AS max_days_to_submit
FROM STARTER_KIT.CLAIMS c JOIN STARTER_KIT.PROVIDERS pv ON pv.provider_id = c.provider_id
WHERE c.submit_date IS NOT NULL
GROUP BY pv.specialty ORDER BY avg_days_to_submit DESC"""},
    {"q": "Which pending claims have an approved EHR prior auth that isn't on the claim?", "chart": ('table', '', ''),
     "sql": """SELECT m.claim_id, c.payer_id, c.cpt_code, c.amount, m.ehr_auth_number, m.ehr_decision_date,
       sc.risk_score, sc.recommended_action AS rec_action
FROM STARTER_KIT.V_EHR_AUTH_MATCH m
JOIN STARTER_KIT.CLAIMS c ON c.claim_id = m.claim_id
JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = m.claim_id
WHERE m.claim_status = 'PENDING' AND m.approved_auth_not_on_claim = 1
ORDER BY sc.risk_score DESC"""},
    {"q": "How many pending claims are billed to a payer the EHR doesn't verify, by payer?", "chart": ('bar', 'BILLED_PAYER', 'CLAIMS'),
     "sql": """SELECT v.billed_payer, COUNT(*) AS claims, SUM(c.amount) AS billed_dollars
FROM STARTER_KIT.V_EHR_COVERAGE_CHECK v
JOIN STARTER_KIT.CLAIMS c ON c.claim_id = v.claim_id
WHERE v.claim_status = 'PENDING' AND (v.ehr_verified_payer IS NULL OR v.ehr_verified_payer <> v.billed_payer)
GROUP BY v.billed_payer ORDER BY claims DESC"""},
    {"q": 'How many claims arrived via Kafka per hour, and how many were blocked?', "chart": ('bar', 'INGEST_HOUR', 'CLAIMS'),
     "sql": """SELECT TO_CHAR(TRUNC(s.ingested_at, 'HH'), 'YYYY-MM-DD HH24:MI') AS ingest_hour, COUNT(*) AS claims,
       SUM(CASE WHEN sc.recommended_action = 'BLOCK' THEN 1 ELSE 0 END) AS block_count,
       ROUND(100.0 * SUM(CASE WHEN sc.recommended_action = 'BLOCK' THEN 1 ELSE 0 END) / COUNT(*), 2) AS block_rate_pct
FROM STARTER_KIT.STREAM_INGEST s
LEFT JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = s.claim_id
GROUP BY TO_CHAR(TRUNC(s.ingested_at, 'HH'), 'YYYY-MM-DD HH24:MI') ORDER BY ingest_hour"""},
    {"q": 'Which alert rules fired most in the last 7 days, and how many are still open?', "chart": ('bar', 'RULE_NAME', 'ALERTS'),
     "sql": """SELECT r.name AS rule_name, r.severity, COUNT(e.event_id) AS alerts,
       SUM(CASE WHEN e.status = 'OPEN' THEN 1 ELSE 0 END) AS still_open, SUM(e.amount) AS dollars_flagged
FROM STARTER_KIT.ALERT_RULES r
LEFT JOIN STARTER_KIT.ALERT_EVENTS e ON e.rule_id = r.rule_id AND e.fired_at >= ADD_DAYS(CURRENT_TIMESTAMP, -7)
GROUP BY r.name, r.severity ORDER BY alerts DESC"""},
    {"q": 'Which routing rules or thresholds were changed recently, by whom and why?', "chart": ('table', '', ''),
     "sql": """SELECT TO_CHAR(changed_at, 'YYYY-MM-DD HH24:MI') AS changed, actor, object_type, object_key, field_name,
       old_value, new_value, reason
FROM STARTER_KIT.RULE_CHANGES ORDER BY change_id DESC LIMIT 50"""},
    {"q": 'Which services logged errors or warnings in the last 24 hours?', "chart": ('bar', 'SERVICE', 'ISSUES'),
     "sql": """SELECT service, COUNT(*) AS issues,
       SUM(CASE WHEN log_level = 'ERROR' THEN 1 ELSE 0 END) AS err_count,
       SUM(CASE WHEN log_level = 'WARN' THEN 1 ELSE 0 END) AS warn_count,
       MAX(event) AS example_event, TO_CHAR(MAX(ts), 'YYYY-MM-DD HH24:MI') AS last_seen
FROM STARTER_KIT.SHIELD_LOG
WHERE log_level IN ('ERROR', 'WARN') AND ts >= ADD_HOURS(CURRENT_TIMESTAMP, -24)
GROUP BY service ORDER BY issues DESC"""},
]

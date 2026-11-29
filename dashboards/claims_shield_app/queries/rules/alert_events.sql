-- Alert inbox ({alert_status} = OPEN | ALL), newest first
SELECT e.event_id AS EVENT_ID, TO_CHAR(e.fired_at, 'YYYY-MM-DD HH24:MI:SS') AS FIRED_AT, e.severity AS SEVERITY,
       e.rule_id AS RULE_ID, e.title AS TITLE, e.claim_id AS CLAIM_ID, e.payer_id AS PAYER_ID, e.amount AS AMOUNT,
       e.status AS ALERT_STATUS, e.acked_by AS ACKED_BY,
       TRIM(CASE WHEN e.kafka_sent_at IS NOT NULL THEN 'Kafka ' ELSE '' END ||
            CASE WHEN e.slack_sent_at IS NOT NULL THEN 'Slack ' ELSE '' END ||
            CASE WHEN e.slack_error IS NOT NULL THEN 'Slack-error ' ELSE '' END) AS DELIVERED
FROM STARTER_KIT.ALERT_EVENTS e
WHERE {alert_status!s} = 'ALL' OR e.status = {alert_status!s}
ORDER BY e.event_id DESC
LIMIT 500

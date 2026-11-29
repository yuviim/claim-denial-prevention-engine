SELECT r.rule_id AS RULE_ID, r.rule_type AS RULE_TYPE, r.name AS NAME, r.threshold AS THRESHOLD, r.unit AS UNIT,
       r.severity AS SEVERITY, r.channels AS CHANNELS, CASE WHEN r.enabled THEN 'Y' ELSE 'N' END AS ENABLED,
       r.description AS DESCRIPTION, TO_CHAR(r.last_evaluated_at, 'HH24:MI:SS') AS LAST_EVALUATED,
       COALESCE(e.open_events, 0) AS OPEN_EVENTS, COALESCE(e.fired_24h, 0) AS FIRED_24H
FROM STARTER_KIT.ALERT_RULES r
LEFT JOIN (SELECT rule_id, SUM(CASE WHEN status = 'OPEN' THEN 1 ELSE 0 END) AS open_events,
                  SUM(CASE WHEN fired_at >= ADD_HOURS(CURRENT_TIMESTAMP, -24) THEN 1 ELSE 0 END) AS fired_24h
           FROM STARTER_KIT.ALERT_EVENTS GROUP BY rule_id) e ON e.rule_id = r.rule_id
ORDER BY r.rule_id

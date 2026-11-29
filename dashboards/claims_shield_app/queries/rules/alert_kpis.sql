SELECT a.open_critical AS OPEN_CRITICAL, a.open_warning AS OPEN_WARNING, a.fired_24h AS FIRED_24H,
       a.undelivered_slack AS UNDELIVERED_SLACK,
       d.last_beat AS DISPATCHER_LAST_BEAT, d.secs AS DISPATCHER_SECS, d.slack AS SLACK_CONFIGURED
FROM (SELECT SUM(CASE WHEN status = 'OPEN' AND severity = 'CRITICAL' THEN 1 ELSE 0 END) AS open_critical,
             SUM(CASE WHEN status = 'OPEN' AND severity <> 'CRITICAL' THEN 1 ELSE 0 END) AS open_warning,
             SUM(CASE WHEN fired_at >= ADD_HOURS(CURRENT_TIMESTAMP, -24) THEN 1 ELSE 0 END) AS fired_24h,
             SUM(CASE WHEN channels LIKE '%SLACK%' AND slack_sent_at IS NULL AND status = 'OPEN' THEN 1 ELSE 0 END)
                 AS undelivered_slack
      FROM STARTER_KIT.ALERT_EVENTS) a
CROSS JOIN (
      SELECT TO_CHAR(MAX(ts), 'YYYY-MM-DD HH24:MI:SS') AS last_beat,
             SECONDS_BETWEEN(CURRENT_TIMESTAMP, MAX(ts)) AS secs,
             MAX(JSON_VALUE(details, '$.slack_configured')) AS slack
      FROM (SELECT ts, details FROM STARTER_KIT.SHIELD_LOG
            WHERE service = 'alert-dispatcher' AND event IN ('heartbeat', 'dispatcher_started')
            ORDER BY ts DESC LIMIT 1) x) d

-- Unified feed: service logs + human claim actions, newest first
SELECT * FROM (
    SELECT TO_CHAR(ts, 'YYYY-MM-DD HH24:MI:SS') AS TS, service AS SERVICE, log_level AS LOG_LEVEL, event AS EVENT,
           claim_id AS CLAIM_ID, actor AS ACTOR, CAST(duration_ms AS DOUBLE) AS DURATION_MS,
           CAST(cost_usd AS DOUBLE) AS COST_USD, SUBSTR(details, 1, 600) AS DETAILS
    FROM STARTER_KIT.SHIELD_LOG
    WHERE ts > ADD_HOURS(CURRENT_TIMESTAMP, -{hours!d})
    UNION ALL
    SELECT TO_CHAR(created_at, 'YYYY-MM-DD HH24:MI:SS'), 'claim-action', 'INFO', action_type, claim_id, actor, NULL,
           NULL, COALESCE(field_changed || ': ' || COALESCE(old_value, 'none') || ' -> ' || COALESCE(new_value, ''), '')
               || COALESCE(' | ' || note, '')
    FROM STARTER_KIT.CLAIM_ACTIONS
    WHERE created_at > ADD_HOURS(CURRENT_TIMESTAMP, -{hours!d})
) x
WHERE ({service!s} IS NULL OR x.SERVICE = {service!s})
  AND ({level!s} IS NULL OR x.LOG_LEVEL = {level!s})
ORDER BY x.TS DESC
LIMIT 1000

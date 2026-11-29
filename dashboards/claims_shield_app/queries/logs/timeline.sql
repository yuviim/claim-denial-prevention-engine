-- Events per bucket by service
SELECT TO_CHAR(TRUNC(ts, {grain!s}), 'YYYY-MM-DD HH24:MI') AS BUCKET, service AS SERVICE, COUNT(*) AS EVENTS,
       SUM(CASE WHEN log_level = 'ERROR' THEN 1 ELSE 0 END) AS ERR_COUNT
FROM STARTER_KIT.SHIELD_LOG
WHERE ts > ADD_HOURS(CURRENT_TIMESTAMP, -{hours!d})
GROUP BY TRUNC(ts, {grain!s}), service
ORDER BY 1, 2

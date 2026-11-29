-- Kafka streaming KPIs (STREAM_INGEST lineage + processor batch logs)
WITH b AS (
    SELECT ts, duration_ms, details FROM STARTER_KIT.SHIELD_LOG
    WHERE service = 'stream-processor' AND event = 'batch_scored'
)
SELECT (SELECT COUNT(*) FROM STARTER_KIT.STREAM_INGEST) AS STREAMED_TOTAL,
       (SELECT COUNT(*) FROM STARTER_KIT.STREAM_INGEST WHERE ingested_at > ADD_HOURS(CURRENT_TIMESTAMP, -1)) AS STREAMED_1H,
       (SELECT COUNT(DISTINCT batch_id) FROM STARTER_KIT.STREAM_INGEST) AS BATCHES,
       (SELECT TO_CHAR(MAX(ingested_at), 'YYYY-MM-DD HH24:MI:SS') FROM STARTER_KIT.STREAM_INGEST) AS LAST_INGEST,
       (SELECT CAST(MEDIAN(CAST(JSON_VALUE(details, '$.end_to_end_ms_p50') AS DOUBLE)) AS DOUBLE) FROM b) AS P50_E2E_MS,
       (SELECT CAST(MEDIAN(duration_ms) AS DOUBLE) FROM b) AS P50_SCORING_MS,
       (SELECT COUNT(*) FROM STARTER_KIT.SHIELD_LOG WHERE service = 'stream-processor' AND event = 'event_rejected') AS DLQ,
       (SELECT TO_CHAR(MAX(ts), 'YYYY-MM-DD HH24:MI:SS') FROM STARTER_KIT.SHIELD_LOG
        WHERE service = 'stream-processor') AS LAST_HEARTBEAT,
       (SELECT SECONDS_BETWEEN(CURRENT_TIMESTAMP, MAX(ts)) FROM STARTER_KIT.SHIELD_LOG
        WHERE service = 'stream-processor') AS SECS_SINCE_HEARTBEAT,
       (SELECT MAX(event) FROM (SELECT event FROM STARTER_KIT.SHIELD_LOG
        WHERE service = 'stream-processor' AND event IN ('processor_started', 'processor_stopped', 'batch_failed')
        ORDER BY log_id DESC LIMIT 1)) AS LAST_LIFECYCLE
FROM DUAL

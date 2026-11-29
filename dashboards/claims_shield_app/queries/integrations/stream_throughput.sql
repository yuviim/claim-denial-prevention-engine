-- Streamed claims per minute (last 2 hours) by route
SELECT TO_CHAR(TRUNC(i.ingested_at, 'MI'), 'YYYY-MM-DD HH24:MI') AS MINUTE_TS, COUNT(*) AS CLAIMS,
       SUM(CASE WHEN s.recommended_action = 'BLOCK' THEN 1 ELSE 0 END) AS BLOCK_COUNT
FROM STARTER_KIT.STREAM_INGEST i LEFT JOIN STARTER_KIT.CLAIM_SCORES s ON s.claim_id = i.claim_id
WHERE i.ingested_at > ADD_HOURS(CURRENT_TIMESTAMP, -2)
GROUP BY TRUNC(i.ingested_at, 'MI')
ORDER BY 1

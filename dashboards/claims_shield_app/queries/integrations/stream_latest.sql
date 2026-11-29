-- Most recent claims that arrived over Kafka, with their in-database decision
SELECT i.claim_id AS CLAIM_ID, TO_CHAR(i.ingested_at, 'HH24:MI:SS') AS INGESTED, i.kafka_partition AS PART,
       i.kafka_offset AS KAFKA_OFFSET, c.payer_id AS PAYER_ID, c.cpt_code AS CPT, CAST(c.amount AS DOUBLE) AS AMOUNT,
       CAST(s.risk_score AS DOUBLE) AS RISK_SCORE, s.recommended_action AS REC_ACTION,
       JSON_VALUE(s.top_factors, '$[0].label') AS TOP_FACTOR, c.status AS STATUS
FROM STARTER_KIT.STREAM_INGEST i
JOIN STARTER_KIT.CLAIMS c ON c.claim_id = i.claim_id
LEFT JOIN STARTER_KIT.CLAIM_SCORES s ON s.claim_id = i.claim_id
ORDER BY i.ingested_at DESC, i.kafka_offset DESC
LIMIT 50

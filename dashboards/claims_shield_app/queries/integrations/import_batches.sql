-- File import history (no file content, no PHI): what was loaded, when, by whom, with what result
SELECT TO_CHAR(loaded_at, 'YYYY-MM-DD HH24:MI') AS LOADED_AT, file_name AS FILE_NAME, file_type AS FILE_TYPE,
       load_mode AS LOAD_MODE, records_in AS RECORDS_IN, inserted AS INSERTED, updated AS UPDATED, skipped AS SKIPPED,
       denials AS DENIALS, warnings AS WARNINGS, loaded_by AS LOADED_BY, ROUND(duration_ms / 1000, 1) AS SECONDS,
       batch_id AS BATCH_ID
FROM STARTER_KIT.IMPORT_BATCHES
ORDER BY loaded_at DESC
LIMIT 200

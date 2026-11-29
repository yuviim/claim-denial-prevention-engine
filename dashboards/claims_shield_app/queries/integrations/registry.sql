-- User-added data sources (FEDERATED registry, maintained by the integration service; no secrets in it)
SELECT s.source_name AS SOURCE_NAME, s.display_name AS DISPLAY_NAME, s.source_type AS SOURCE_TYPE,
       s.host AS HOST, s.port AS PORT, s.database_name AS DATABASE_NAME, s.username AS USERNAME,
       s.source_status AS SOURCE_STATUS, s.tables_exposed AS TABLES_EXPOSED,
       TO_CHAR(s.created_at, 'YYYY-MM-DD HH24:MI') AS CREATED_AT, s.created_by AS CREATED_BY,
       COALESCE(t.total_rows, 0) AS TOTAL_ROWS
FROM FEDERATED.DATA_SOURCES s
LEFT JOIN (SELECT source_name, SUM(est_rows) AS total_rows FROM FEDERATED.SOURCE_TABLES GROUP BY source_name) t
       ON t.source_name = s.source_name
WHERE s.source_status <> 'REMOVED'
ORDER BY s.created_at

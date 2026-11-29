-- Tables exposed from user-added sources, as live federated views
SELECT t.source_name AS SOURCE_NAME, t.src_schema || '.' || t.src_table AS SOURCE_TABLE, t.view_name AS VIEW_NAME,
       t.column_count AS COLUMNS_N, t.est_rows AS ROWS_N,
       CASE WHEN t.ask_visible THEN 'Yes' ELSE 'No (may contain PHI)' END AS ASK_VISIBLE,
       TO_CHAR(t.exposed_at, 'YYYY-MM-DD HH24:MI') AS EXPOSED_AT, t.exposed_by AS EXPOSED_BY
FROM FEDERATED.SOURCE_TABLES t
ORDER BY t.source_name, t.view_name

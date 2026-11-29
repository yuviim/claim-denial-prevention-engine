-- Rule change audit trail (append-only)
SELECT change_id AS CHANGE_ID, TO_CHAR(changed_at, 'YYYY-MM-DD HH24:MI:SS') AS CHANGED_AT, actor AS ACTOR,
       object_type AS OBJECT_TYPE, object_key AS OBJECT_KEY, field_name AS FIELD_NAME,
       old_value AS OLD_VALUE, new_value AS NEW_VALUE, reason AS REASON
FROM STARTER_KIT.RULE_CHANGES
ORDER BY change_id DESC
LIMIT 500

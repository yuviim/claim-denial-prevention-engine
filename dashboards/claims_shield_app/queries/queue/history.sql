-- Audit trail for one claim, newest first
SELECT TO_CHAR(created_at, 'YYYY-MM-DD HH24:MI') AS AT_TS, action_type AS ACTION_TYPE,
       field_changed AS FIELD, old_value AS OLD_VALUE, new_value AS NEW_VALUE,
       CAST(risk_before AS DOUBLE) AS RISK_BEFORE, CAST(risk_after AS DOUBLE) AS RISK_AFTER,
       route_after AS ROUTE_AFTER, actor AS ACTOR, note AS NOTE
FROM STARTER_KIT.claim_actions
WHERE claim_id = {claim_id!s}
ORDER BY action_id DESC
LIMIT 20

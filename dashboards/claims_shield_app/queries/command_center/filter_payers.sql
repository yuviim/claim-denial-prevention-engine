-- Payer filter options (live, never hard-coded)
SELECT payer_id AS OPT_VALUE, name AS OPT_LABEL
FROM STARTER_KIT.payers
ORDER BY name

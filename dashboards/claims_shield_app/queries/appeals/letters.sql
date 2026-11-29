-- Saved drafts for one claim, newest first (stored with PHI placeholders)
SELECT letter_id AS LETTER_ID, version AS VERSION, letter_source AS LETTER_SOURCE, model AS MODEL,
       letter_text AS LETTER_TEXT, enclosures AS ENCLOSURES, input_tokens AS INPUT_TOKENS,
       output_tokens AS OUTPUT_TOKENS, request_id AS REQUEST_ID, created_by AS CREATED_BY,
       TO_CHAR(created_at, 'YYYY-MM-DD HH24:MI') AS CREATED_AT
FROM STARTER_KIT.appeal_letters
WHERE claim_id = {claim_id!s}
ORDER BY version DESC
LIMIT 10

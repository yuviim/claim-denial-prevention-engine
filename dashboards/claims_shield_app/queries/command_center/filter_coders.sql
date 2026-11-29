-- Coder persona options, busiest coders first
SELECT cd.coder_id AS OPT_VALUE,
       cd.name || ' (' || cd.credential || ')' AS OPT_LABEL,
       COUNT(c.claim_id) AS CLAIMS
FROM STARTER_KIT.coders cd
LEFT JOIN STARTER_KIT.claims c ON c.coder_id = cd.coder_id
GROUP BY cd.coder_id, cd.name, cd.credential
ORDER BY CLAIMS DESC

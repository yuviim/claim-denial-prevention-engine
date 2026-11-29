-- Payers with filing limits and current pending workload (Screen 8)
SELECT p.payer_id AS PAYER_ID, p.name AS PAYER_NAME, p.payer_type AS PAYER_TYPE,
       p.filing_limit_days AS FILING_LIMIT_DAYS, p.appeal_window_days AS APPEAL_WINDOW_DAYS,
       COALESCE(q.pending, 0) AS PENDING, COALESCE(q.blk, 0) AS BLOCK_COUNT, r.n_rules AS RULES
FROM STARTER_KIT.PAYERS p
LEFT JOIN (SELECT c.payer_id, COUNT(*) AS pending,
                  SUM(CASE WHEN sc.recommended_action = 'BLOCK' THEN 1 ELSE 0 END) AS blk
           FROM STARTER_KIT.CLAIMS c JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = c.claim_id
           WHERE c.status = 'PENDING' GROUP BY c.payer_id) q ON q.payer_id = p.payer_id
LEFT JOIN (SELECT payer_id, COUNT(*) AS n_rules FROM STARTER_KIT.PAYER_RULES GROUP BY payer_id) r
       ON r.payer_id = p.payer_id
ORDER BY p.name

-- Routing thresholds for one payer, by CPT, with the pending claims each rule currently governs
SELECT pr.cpt_code AS CPT, cr.description AS DESCRIPTION,
       CAST(pr.auto_submit_threshold AS DECIMAL(3,0)) AS AUTO_T, CAST(pr.block_threshold AS DECIMAL(3,0)) AS BLOCK_T,
       CASE WHEN pr.requires_prior_auth THEN 'Y' ELSE 'N' END AS REQ_PA,
       COALESCE(q.pending, 0) AS PENDING
FROM STARTER_KIT.PAYER_RULES pr
LEFT JOIN STARTER_KIT.CODE_REFERENCE cr ON cr.code = pr.cpt_code AND cr.code_system = 'CPT'
LEFT JOIN (SELECT cpt_code, COUNT(*) AS pending FROM STARTER_KIT.CLAIMS
           WHERE status = 'PENDING' AND payer_id = {payer!s} GROUP BY cpt_code) q ON q.cpt_code = pr.cpt_code
WHERE pr.payer_id = {payer!s}
ORDER BY pr.cpt_code

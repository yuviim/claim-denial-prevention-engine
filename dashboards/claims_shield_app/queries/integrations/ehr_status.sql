-- Federated EHR (PostgreSQL) health: live counts read through STARTER_KIT.EHR_FETCH
-- (UDF-backed views can't sit in scalar subqueries -> joined derived tables)
SELECT a.auths AS AUTHS, a.approved AS APPROVED_AUTHS, d.docs AS DOCUMENTS, d.unsigned AS UNSIGNED_DOCS,
       m.n AS AUTH_NOT_ON_CLAIM, v.n AS COVERAGE_MISMATCH
FROM (SELECT COUNT(*) AS auths, SUM(CASE WHEN status = 'APPROVED' THEN 1 ELSE 0 END) AS approved
      FROM EHR.PRIOR_AUTHORIZATIONS) a
CROSS JOIN (SELECT COUNT(*) AS docs, SUM(CASE WHEN NOT signed THEN 1 ELSE 0 END) AS unsigned
            FROM EHR.CLINICAL_DOCUMENTS) d
CROSS JOIN (SELECT COUNT(DISTINCT claim_id) AS n FROM STARTER_KIT.V_EHR_AUTH_MATCH
            WHERE claim_status = 'PENDING' AND approved_auth_not_on_claim) m
CROSS JOIN (SELECT COUNT(*) AS n FROM STARTER_KIT.V_EHR_COVERAGE_CHECK WHERE coverage_status <> 'OK') v

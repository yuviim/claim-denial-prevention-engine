-- Live performance of the deployed denial-risk model by month of service, on adjudicated claims scored in-database.
-- One pass: claims -> histogram (month x score: denied / paid counts). AUC = Mann-Whitney rank-sum over the
-- histogram (ties count 1/2); F1 inputs at the model threshold {threshold} (risk score) from the same histogram.
-- Stays fast at 10M+ claims (no per-claim ranking).
WITH h AS (
    SELECT TO_CHAR(TRUNC(c.service_date, 'MM'), 'YYYY-MM') AS svc_month, sc.risk_score AS score,
           SUM(CASE WHEN c.status = 'DENIED' THEN 1 ELSE 0 END) AS pos,
           SUM(CASE WHEN c.status = 'PAID' THEN 1 ELSE 0 END) AS neg
    FROM STARTER_KIT.CLAIMS c JOIN STARTER_KIT.CLAIM_SCORES sc ON sc.claim_id = c.claim_id
    WHERE c.status IN ('PAID', 'DENIED')
    GROUP BY TO_CHAR(TRUNC(c.service_date, 'MM'), 'YYYY-MM'), sc.risk_score
),
r AS (SELECT h.*, COALESCE(SUM(neg) OVER (PARTITION BY svc_month ORDER BY score
                                          ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) AS neg_below
      FROM h)
SELECT svc_month AS SVC_MONTH, SUM(pos + neg) AS CLAIMS, SUM(pos) AS DENIED,
       CAST(SUM(pos * (neg_below + 0.5 * neg)) / NULLIF(SUM(pos) * SUM(neg), 0) AS DOUBLE) AS AUC,
       SUM(CASE WHEN score >= {threshold!f} THEN pos ELSE 0 END) AS TP,
       SUM(CASE WHEN score >= {threshold!f} THEN neg ELSE 0 END) AS FP,
       SUM(CASE WHEN score <  {threshold!f} THEN pos ELSE 0 END) AS FN,
       CAST(SUM(score * (pos + neg)) / SUM(pos + neg) / 100 AS DOUBLE) AS MEAN_PRED,
       CAST(SUM(pos) / SUM(pos + neg) AS DOUBLE) AS DENIAL_RATE
FROM r
GROUP BY svc_month
ORDER BY svc_month

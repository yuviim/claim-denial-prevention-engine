-- FirstPass demo (synthetic) denial rate before / after go-live, adjudicated claims, by date of service
SELECT CASE WHEN service_date < TO_DATE({go_live!s}, 'YYYY-MM-DD') THEN 'PRE' ELSE 'POST' END AS ERA,
       CAST(SUM(CASE WHEN status = 'DENIED' THEN 1 ELSE 0 END) AS DOUBLE) / COUNT(*) AS RATE, COUNT(*) AS CLAIMS
FROM STARTER_KIT.CLAIMS
WHERE status IN ('PAID', 'DENIED')
GROUP BY CASE WHEN service_date < TO_DATE({go_live!s}, 'YYYY-MM-DD') THEN 'PRE' ELSE 'POST' END

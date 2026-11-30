-- Real denial-reason mix reported by HealthCare.gov insurers (plan-level, summed)
SELECT reason AS REASON, firstpass_category AS CATEGORY, denials AS DENIALS,
       CAST(denials AS DOUBLE) / SUM(denials) OVER () AS SHARE
FROM STARTER_KIT.BENCHMARK_DENIAL_REASONS
ORDER BY denials DESC

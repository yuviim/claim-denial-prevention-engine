-- REAL public benchmark: CMS Transparency in Coverage PUF (HealthCare.gov insurers, in-network claims)
SELECT SUM(claims_denied_in) / NULLIF(SUM(claims_received_in), 0) AS WEIGHTED_RATE,
       PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY denial_rate_in) AS MEDIAN_RATE,
       PERCENTILE_CONT(0.25) WITHIN GROUP (ORDER BY denial_rate_in) AS P25_RATE,
       PERCENTILE_CONT(0.75) WITHIN GROUP (ORDER BY denial_rate_in) AS P75_RATE,
       COUNT(*) AS INSURERS, SUM(claims_received_in) AS CLAIMS,
       SUM(CASE WHEN appeals_filed > 0 AND appeals_overturned IS NOT NULL THEN appeals_overturned END)
         / NULLIF(SUM(CASE WHEN appeals_filed > 0 AND appeals_overturned IS NOT NULL THEN appeals_filed END), 0)
         AS APPEAL_OVERTURN_RATE,
       MAX(data_year) AS DATA_YEAR, MAX(source_desc) AS SOURCE_DESC
FROM STARTER_KIT.BENCHMARK_ISSUER_DENIALS
WHERE denial_rate_in IS NOT NULL AND claims_received_in >= 1000

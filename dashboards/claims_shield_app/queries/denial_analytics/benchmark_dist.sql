-- Insurers by in-network denial rate, 2-point bins (insurers with >= 1,000 in-network claims)
SELECT CAST(FLOOR(denial_rate_in * 50) * 2 AS DECIMAL(4,0)) AS BIN_PCT, COUNT(*) AS INSURERS,
       SUM(claims_received_in) AS CLAIMS
FROM STARTER_KIT.BENCHMARK_ISSUER_DENIALS
WHERE denial_rate_in IS NOT NULL AND claims_received_in >= 1000
GROUP BY CAST(FLOOR(denial_rate_in * 50) * 2 AS DECIMAL(4,0))
ORDER BY BIN_PCT

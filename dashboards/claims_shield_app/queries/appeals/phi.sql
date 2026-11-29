-- PHI for LOCAL placeholder fill only (never sent to the LLM, never stored in appeal_letters)
SELECT p.first_name || ' ' || p.last_name AS PATIENT_NAME, TO_CHAR(p.dob, 'MM/DD/YYYY') AS DOB,
       MAX(e.member_id) AS MEMBER_ID
FROM STARTER_KIT.claims c
JOIN STARTER_KIT.patients p ON p.patient_id = c.patient_id
LEFT JOIN STARTER_KIT.eligibility e ON e.patient_id = c.patient_id AND e.payer_id = c.payer_id
WHERE c.claim_id = {claim_id!s}
GROUP BY p.first_name, p.last_name, p.dob

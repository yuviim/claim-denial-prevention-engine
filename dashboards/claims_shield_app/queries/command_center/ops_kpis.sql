-- One row: pre-submit queue exposure and the appeals position
WITH anchor AS (SELECT MAX(adjudication_date) AS as_of FROM STARTER_KIT.claims),
queue AS (
    SELECT COUNT(*) AS pending_claims,
           SUM(CASE WHEN s.recommended_action IN ('BLOCK', 'REVIEW') THEN 1 ELSE 0 END) AS at_risk_claims,
           SUM(CASE WHEN s.recommended_action = 'BLOCK' THEN 1 ELSE 0 END)              AS blocked_claims,
           SUM(CASE WHEN s.recommended_action IN ('BLOCK', 'REVIEW') THEN c.amount ELSE 0 END) AS at_risk_amt
    FROM STARTER_KIT.claims c
    LEFT JOIN STARTER_KIT.claim_scores s ON s.claim_id = c.claim_id
    WHERE c.status = 'PENDING'
      AND ({payer!s} IS NULL OR c.payer_id = {payer!s})
      AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
),
appeals AS (
    SELECT SUM(CASE WHEN d.appeal_status IN ('NOT_STARTED', 'IN_PROGRESS') THEN 1 ELSE 0 END)               AS open_appeals,
           SUM(CASE WHEN d.appeal_status IN ('NOT_STARTED', 'IN_PROGRESS') THEN d.denied_amount ELSE 0 END) AS open_appeal_amt,
           SUM(CASE WHEN d.appeal_status = 'NOT_STARTED' AND d.appeal_deadline <= ADD_DAYS(a.as_of, 14)
                    THEN 1 ELSE 0 END)                                                                       AS due_14d,
           SUM(CASE WHEN d.appeal_status = 'WON' AND d.appeal_resolved_date > ADD_DAYS(a.as_of, -{days!d})
                    THEN d.recovery_amount ELSE 0 END)                                                       AS recovered_amt
    FROM STARTER_KIT.denial_history d
    JOIN STARTER_KIT.claims c ON c.claim_id = d.claim_id
    CROSS JOIN anchor a
    WHERE ({payer!s} IS NULL OR c.payer_id = {payer!s})
      AND ({coder!s} IS NULL OR c.coder_id = {coder!s})
)
SELECT q.pending_claims AS PENDING_CLAIMS, q.at_risk_claims AS AT_RISK_CLAIMS, q.blocked_claims AS BLOCKED_CLAIMS,
       CAST(q.at_risk_amt AS DOUBLE) AS AT_RISK_AMT,
       ap.open_appeals AS OPEN_APPEALS, CAST(ap.open_appeal_amt AS DOUBLE) AS OPEN_APPEAL_AMT,
       ap.due_14d AS DUE_14D, CAST(ap.recovered_amt AS DOUBLE) AS RECOVERED_AMT
FROM queue q CROSS JOIN appeals ap

-- Exact TreeSHAP breakdown for one claim + model-estimated what-if scenarios.
-- Each scenario overrides only the features a fix would change; scenarios that don't apply
-- to this claim are filtered out. 'all_fixes' appears only when 2+ fixes apply.
WITH f AS (
    SELECT * FROM STARTER_KIT.claim_features_v WHERE claim_id = {claim_id!s}
),
sc AS (
    SELECT 'actual' AS scenario FROM DUAL UNION ALL
    SELECT 'fix_pa' FROM DUAL UNION ALL
    SELECT 'fix_coding' FROM DUAL UNION ALL
    SELECT 'fix_modifier' FROM DUAL UNION ALL
    SELECT 'fix_eligibility' FROM DUAL UNION ALL
    SELECT 'all_fixes' FROM DUAL
),
applicable AS (
    SELECT sc.scenario, f.*,
           f.is_pa_missing AS need_pa,
           CASE WHEN f.is_dx_cpt_valid = 0 OR f.is_invalid_icd = 1 THEN 1 ELSE 0 END AS need_coding,
           CASE WHEN f.is_modifier_missing = 1 OR f.is_laterality_conflict = 1 THEN 1 ELSE 0 END AS need_modifier,
           f.is_eligibility_gap AS need_elig
    FROM f CROSS JOIN sc
)
SELECT STARTER_KIT.denial_risk_explain(
    scenario,
    days_to_submit, days_left_to_filing_limit, is_filing_late, filing_limit_days, requires_prior_auth,
    CASE WHEN scenario IN ('fix_pa', 'all_fixes') AND need_pa = 1 THEN 1 ELSE has_prior_auth END,
    CASE WHEN scenario IN ('fix_pa', 'all_fixes') THEN 0 ELSE is_pa_missing END,
    CASE WHEN scenario IN ('fix_coding', 'all_fixes') THEN 1 ELSE is_dx_cpt_valid END,
    CASE WHEN scenario IN ('fix_coding', 'all_fixes') THEN 0 ELSE is_invalid_icd END,
    laterality_required,
    CASE WHEN scenario IN ('fix_modifier', 'all_fixes') THEN 0 ELSE is_modifier_missing END,
    CASE WHEN scenario IN ('fix_modifier', 'all_fixes') THEN 0 ELSE is_laterality_conflict END,
    is_em_level5, is_low_value_procedure,
    CASE WHEN scenario IN ('fix_eligibility', 'all_fixes') THEN 0 ELSE is_eligibility_gap END,
    copay, deductible_remaining, coder_years_experience, coder_error_rate, log_amount, is_high_dollar,
    units, patient_age, provider_id, payer_id, payer_type, cpt_code, specialty, plan_type, place_of_service,
    coder_credential)
FROM applicable
WHERE scenario = 'actual'
   OR (scenario = 'fix_pa' AND need_pa = 1)
   OR (scenario = 'fix_coding' AND need_coding = 1)
   OR (scenario = 'fix_modifier' AND need_modifier = 1)
   OR (scenario = 'fix_eligibility' AND need_elig = 1)
   OR (scenario = 'all_fixes' AND need_pa + need_coding + need_modifier + need_elig >= 2)
GROUP BY scenario

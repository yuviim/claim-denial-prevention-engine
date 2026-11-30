-- =====================================================================================
-- Claims Shield — Brick 5: in-database ML scoring (PYSHIELD script language container)
--
--   denial_risk_scorer       SET    XGBoost   -> risk_score 0-100, route, top-3 SHAP factors
--   prior_auth_predictor     SCALAR LightGBM  -> P(prior auth required)
--   coding_accuracy_checker  SCALAR sklearn + edits -> JSON {verdict PASS|WARN|FAIL, reasons}
--   shield_score_claims      Lua orchestration: scores claims, writes claim_scores + claims.risk_score
--
-- Model resolution: every UDF reads /buckets/bfsdefault/default/claims_shield/models/CURRENT
-- (e.g. "v1") once per UDF VM, then loads that directory's artifacts AND its own copy of
-- shield_features.py, so features always match the model version they were trained with.
-- Promote / roll back: PROMOTE_ONLY=1 training/deploy_models.sh v2   (no SQL change needed)
-- =====================================================================================

OPEN SCHEMA STARTER_KIT;

-- -------------------------------------------------------------------------------------
-- 1. denial_risk_scorer (SET, batch)
--    SELECT denial_risk_scorer(<34 cols>) FROM claim_features_v WHERE ... GROUP BY IPROC();
-- -------------------------------------------------------------------------------------
CREATE OR REPLACE PYSHIELD SET SCRIPT denial_risk_scorer(
    claim_id                   VARCHAR(12),
    days_to_submit             DOUBLE,
    days_left_to_filing_limit  DOUBLE,
    is_filing_late             DOUBLE,
    filing_limit_days          DOUBLE,
    requires_prior_auth        DOUBLE,
    has_prior_auth             DOUBLE,
    is_pa_missing              DOUBLE,
    is_dx_cpt_valid            DOUBLE,
    is_invalid_icd             DOUBLE,
    laterality_required        DOUBLE,
    is_modifier_missing        DOUBLE,
    is_laterality_conflict     DOUBLE,
    is_em_level5               DOUBLE,
    is_low_value_procedure     DOUBLE,
    is_eligibility_gap         DOUBLE,
    copay                      DOUBLE,
    deductible_remaining       DOUBLE,
    coder_years_experience     DOUBLE,
    coder_error_rate           DOUBLE,
    log_amount                 DOUBLE,
    is_high_dollar             DOUBLE,
    units                      DOUBLE,
    patient_age                DOUBLE,
    provider_id                VARCHAR(10),
    payer_id                   VARCHAR(20),
    payer_type                 VARCHAR(30),
    cpt_code                   VARCHAR(5),
    specialty                  VARCHAR(50),
    plan_type                  VARCHAR(30),
    place_of_service           VARCHAR(2),
    coder_credential           VARCHAR(10),
    auto_submit_threshold      DOUBLE,
    block_threshold            DOUBLE
)
EMITS (
    claim_id            VARCHAR(12),
    risk_score          DOUBLE,          -- 100 * P(denial), calibrated
    risk_band           VARCHAR(10),     -- LOW | MEDIUM | HIGH | CRITICAL
    recommended_action  VARCHAR(12),     -- AUTO_SUBMIT | REVIEW | BLOCK (payer x CPT thresholds)
    top_factors         VARCHAR(4000),   -- JSON: [{factor,label,carc,impact,fix}, ...] (TreeSHAP)
    model_version       VARCHAR(20)
) AS
import json
import sys

import numpy as np
import pandas as pd

MODELS = "/buckets/bfsdefault/default/claims_shield/models"
_M = {}


def _load():
    if not _M:
        version = open(MODELS + "/CURRENT").read().strip()
        d = MODELS + "/" + version
        if d not in sys.path:
            sys.path.insert(0, d)
        import shield_features as sf
        import xgboost as xgb
        spec = json.load(open(d + "/denial_risk_spec.json"))
        bst = xgb.Booster()
        bst.load_model(d + "/denial_risk_xgb.ubj")
        bst.set_param({"nthread": 1})  # Exasol parallelises across UDF instances
        required = spec["numeric"] + list(spec["target_encode"]) + list(spec["categorical"])
        _M.update(version=version, sf=sf, xgb=xgb, spec=spec, bst=bst, required=required)
    return _M


def _band(score):
    return np.select([score < 20, score < 50, score < 75], ["LOW", "MEDIUM", "HIGH"], "CRITICAL")


def run(ctx):
    m = _load()
    sf, xgb, spec, bst = m["sf"], m["xgb"], m["spec"], m["bst"]
    while True:
        df = ctx.get_dataframe(num_rows=5000)
        if df is None or len(df) == 0:
            break
        df.columns = [c.lower() for c in df.columns]
        missing = [c for c in m["required"] if c not in df.columns]
        if missing:
            raise ValueError("denial_risk_scorer: missing input columns %s for model %s" % (missing, m["version"]))

        dm = xgb.DMatrix(sf.transform(df, spec), feature_names=spec["feature_names"])
        p = bst.predict(dm)
        factors = sf.top_risk_factors(bst.predict(dm, pred_contribs=True), spec, k=3)

        score = np.round(p * 100.0, 2)
        auto = pd.to_numeric(df["auto_submit_threshold"], errors="coerce").to_numpy(dtype=float)
        block = pd.to_numeric(df["block_threshold"], errors="coerce").to_numpy(dtype=float)
        action = np.where(np.isnan(auto) | np.isnan(block), "REVIEW",          # no payer rule -> human review
                 np.where(score >= block, "BLOCK", np.where(score < auto, "AUTO_SUBMIT", "REVIEW")))

        ctx.emit(pd.DataFrame({
            "claim_id": df["claim_id"].astype(str).to_numpy(),
            "risk_score": score.astype(float),
            "risk_band": _band(score),
            "recommended_action": action,
            "top_factors": [json.dumps(f) for f in factors],
            "model_version": m["version"],
        }))
/

-- -------------------------------------------------------------------------------------
-- 2. prior_auth_predictor (SCALAR)
--    Learned from 835 CO-197 history; independent of payer_rules.requires_prior_auth.
--    SELECT prior_auth_predictor(payer_id, payer_type, cpt_code, plan_type, place_of_service,
--                                specialty, amount, units, patient_age) FROM ...
-- -------------------------------------------------------------------------------------
CREATE OR REPLACE PYSHIELD SCALAR SCRIPT prior_auth_predictor(
    payer_id          VARCHAR(20),
    payer_type        VARCHAR(30),
    cpt_code          VARCHAR(5),
    plan_type         VARCHAR(30),
    place_of_service  VARCHAR(2),
    specialty         VARCHAR(50),
    amount            DOUBLE,
    units             DOUBLE,
    patient_age       DOUBLE
)
RETURNS DOUBLE AS
import json
import math
import sys

MODELS = "/buckets/bfsdefault/default/claims_shield/models"
_M = {}


def _load():
    if not _M:
        version = open(MODELS + "/CURRENT").read().strip()
        d = MODELS + "/" + version
        if d not in sys.path:
            sys.path.insert(0, d)
        import shield_features as sf
        import lightgbm as lgb
        _M.update(sf=sf, spec=json.load(open(d + "/prior_auth_spec.json")),
                  model=lgb.Booster(model_file=d + "/prior_auth_lgbm.txt"))
    return _M


def run(ctx):
    m = _load()
    amount = ctx.amount
    rec = {
        "payer_id": ctx.payer_id, "payer_type": ctx.payer_type, "cpt_code": ctx.cpt_code,
        "plan_type": ctx.plan_type, "place_of_service": ctx.place_of_service, "specialty": ctx.specialty,
        # same derivations as claim_features_v
        "log_amount": math.log(amount) if amount is not None and amount > 0 else None,
        "is_high_dollar": 1.0 if amount is not None and amount > 5000 else 0.0,
        "units": ctx.units, "patient_age": ctx.patient_age,
    }
    return float(m["model"].predict(m["sf"].transform_one(rec, m["spec"]), num_threads=1)[0])
/

-- -------------------------------------------------------------------------------------
-- 3. coding_accuracy_checker (SCALAR)
--    Layer 1: deterministic edits (code master validity on DOS, CPT<->ICD crosswalk, RT/LT).
--    Layer 2: sklearn P(coding denial); >= warn threshold -> WARN.
--    Returns JSON: {"verdict","coding_risk","reasons":[{rule,severity,reason}],"model_version"}
--    e.g. SELECT JSON_VALUE(coding_accuracy_checker(...), '$.verdict') ...
-- -------------------------------------------------------------------------------------
CREATE OR REPLACE PYSHIELD SCALAR SCRIPT coding_accuracy_checker(
    cpt_code                VARCHAR(5),
    icd10_code              VARCHAR(10),
    modifier                VARCHAR(2),
    service_date            DATE,
    specialty               VARCHAR(50),
    coder_credential        VARCHAR(10),
    coder_error_rate        DOUBLE,
    coder_years_experience  DOUBLE
)
RETURNS VARCHAR(4000) AS
import json
import sys
from functools import lru_cache

MODELS = "/buckets/bfsdefault/default/claims_shield/models"
_M = {}


def _load():
    if not _M:
        version = open(MODELS + "/CURRENT").read().strip()
        d = MODELS + "/" + version
        if d not in sys.path:
            sys.path.insert(0, d)
        import joblib
        import pandas as pd
        import shield_features as sf
        art = joblib.load(d + "/coding_checker.joblib")
        _M.update(version=version, sf=sf, pd=pd, pipe=art["pipeline"], refs=art["refs"],
                  thr=float(art["warn_threshold"]))
    return _M


@lru_cache(maxsize=200000)
def _coding_risk(cpt, icd, modifier, specialty, credential, err, yrs):
    # inputs repeat heavily (codes x specialty x coder), so the sklearn call is cached
    m = _M
    sf = m["sf"]
    rec = {"cpt_code": cpt, "icd10_code": icd, "modifier": modifier, "specialty": specialty,
           "coder_credential": credential, "coder_error_rate": err, "coder_years_experience": yrs}
    rec.update(sf.coding_derived_flags(cpt, icd, modifier, m["refs"]))
    frame = sf.coding_frame(m["pd"].DataFrame([rec]))
    return float(m["pipe"].predict_proba(frame)[0, 1])


def run(ctx):
    m = _load()
    sf = m["sf"]
    violations = sf.coding_rule_violations(ctx.cpt_code, ctx.icd10_code, ctx.modifier, ctx.service_date, m["refs"])
    risk = _coding_risk(ctx.cpt_code, ctx.icd10_code, ctx.modifier, ctx.specialty, ctx.coder_credential,
                        ctx.coder_error_rate, ctx.coder_years_experience)
    if any(v["severity"] == "FAIL" for v in violations):
        verdict = "FAIL"
    elif violations or risk >= m["thr"]:
        verdict = "WARN"
    else:
        verdict = "PASS"
    if risk >= m["thr"] and verdict != "FAIL":
        violations.append({"rule": "LEARNED_CODING_RISK", "severity": "WARN",
                           "reason": "Learned coding-denial risk %.0f%% (CPT/ICD pair, modifier and coder history)"
                                     % (risk * 100)})
    return json.dumps({"verdict": verdict, "coding_risk": round(risk, 4), "reasons": violations,
                       "model_version": m["version"]})
/

-- -------------------------------------------------------------------------------------
-- 4. Score store + orchestration
-- -------------------------------------------------------------------------------------
-- IF NOT EXISTS: redeploying the UDFs must not wipe live scores (add columns with ALTER TABLE)
CREATE TABLE IF NOT EXISTS claim_scores (
    claim_id            VARCHAR(12)   NOT NULL,
    model_version       VARCHAR(20)   NOT NULL,
    risk_score          DECIMAL(5,2)  NOT NULL,
    risk_band           VARCHAR(10)   NOT NULL,
    recommended_action  VARCHAR(12)   NOT NULL,
    top_factors         VARCHAR(4000),
    pa_probability      DOUBLE,
    coding_verdict      VARCHAR(4),
    coding_result       VARCHAR(4000),
    override_reason     VARCHAR(600),    -- why a guardrail escalated the action (coding, PA, NCCI)
    ncci_edit           VARCHAR(300),    -- CMS NCCI PTP conflict with another line of the same visit (if any)
    scored_at           TIMESTAMP     NOT NULL,
    CONSTRAINT pk_claim_scores PRIMARY KEY (claim_id) ENABLE,
    CONSTRAINT fk_scores_claim FOREIGN KEY (claim_id) REFERENCES claims (claim_id) DISABLE
);

-- shield_lib: shared Lua library.  Usage inside a script:
--     import('STARTER_KIT.SHIELD_LIB', 'lib');  lib.score('claim_id = :v', {v = 'CLM00000001'})
-- score(pred, params) (re)scores every claim in claim_features_v matching pred.
-- pred is always a FIXED predicate chosen by the calling script ('1=1', 'status = :v',
-- 'claim_id = :v'); values are bound through params, never concatenated.
CREATE OR REPLACE SCRIPT shield_lib AS
function score(pred, params)
    -- guardrails are configurable on Screen 8 (SHIELD_SETTINGS); safe defaults if the table is missing/unreadable
    params.pa_thr, params.cf_on, params.nc_on = 0.5, 1, 1
    local ok, st = pquery([[SELECT setting_key, setting_value FROM shield_settings]])
    if ok then
        for i = 1, #st do
            if st[i].SETTING_KEY == 'pa_guardrail_prob' then params.pa_thr = tonumber(st[i].SETTING_VALUE) or 0.5 end
            if st[i].SETTING_KEY == 'coding_fail_guardrail' and st[i].SETTING_VALUE == 'OFF' then params.cf_on = 0 end
            if st[i].SETTING_KEY == 'ncci_guardrail' and st[i].SETTING_VALUE == 'OFF' then params.nc_on = 0 end
        end
    end
    -- 1) denial risk (SET UDF, batched)
    query([[
        MERGE INTO claim_scores t
        USING (
            SELECT denial_risk_scorer(
                claim_id, days_to_submit, days_left_to_filing_limit, is_filing_late, filing_limit_days,
                requires_prior_auth, has_prior_auth, is_pa_missing, is_dx_cpt_valid, is_invalid_icd,
                laterality_required, is_modifier_missing, is_laterality_conflict, is_em_level5,
                is_low_value_procedure, is_eligibility_gap, copay, deductible_remaining,
                coder_years_experience, coder_error_rate, log_amount, is_high_dollar, units, patient_age,
                provider_id, payer_id, payer_type, cpt_code, specialty, plan_type, place_of_service,
                coder_credential, auto_submit_threshold, block_threshold)
            FROM claim_features_v
            WHERE ]] .. pred .. [[
            GROUP BY IPROC()
        ) u ON t.claim_id = u.claim_id
        WHEN MATCHED THEN UPDATE SET
            t.model_version = u.model_version, t.risk_score = u.risk_score, t.risk_band = u.risk_band,
            t.recommended_action = u.recommended_action, t.top_factors = u.top_factors,
            t.scored_at = CURRENT_TIMESTAMP
        WHEN NOT MATCHED THEN INSERT
            (claim_id, model_version, risk_score, risk_band, recommended_action, top_factors, scored_at)
            VALUES (u.claim_id, u.model_version, u.risk_score, u.risk_band, u.recommended_action,
                    u.top_factors, CURRENT_TIMESTAMP)
    ]], params)

    -- 2) prior auth + coding accuracy (SCALAR UDFs) + guardrails:
    --    a hard coding-edit FAIL, or a PA requirement with no auth on file, may never auto-submit -
    --    regardless of how low the denial-risk model scores the claim. The payer's published rule wins
    --    over the PA model: the model only adds claims the rules don't cover (pa_probability >= threshold).
    query([[
        MERGE INTO claim_scores t
        USING (
            SELECT claim_id, has_prior_auth, requires_prior_auth,
                   prior_auth_predictor(payer_id, payer_type, cpt_code, plan_type, place_of_service,
                                        specialty, amount, units, patient_age) AS pa_probability,
                   coding_accuracy_checker(cpt_code, icd10_code, modifier, service_date, specialty,
                                           coder_credential, coder_error_rate, coder_years_experience) AS coding_result
            FROM claim_features_v
            WHERE ]] .. pred .. [[
        ) u ON t.claim_id = u.claim_id
        WHEN MATCHED THEN UPDATE SET
            t.pa_probability = u.pa_probability,
            t.coding_result  = u.coding_result,
            t.coding_verdict = JSON_VALUE(u.coding_result, '$.verdict'),
            t.override_reason = CASE WHEN t.recommended_action = 'AUTO_SUBMIT' THEN
                NULLIF(TRIM(
                    CASE WHEN :cf_on = 1 AND JSON_VALUE(u.coding_result, '$.verdict') = 'FAIL'
                         THEN 'Coding edit failed: ' || JSON_VALUE(u.coding_result, '$.reasons[0].rule') || '. ' END ||
                    CASE WHEN u.requires_prior_auth = 1 AND u.has_prior_auth = 0
                         THEN 'Payer rule requires prior auth for this CPT, none on file.'
                         WHEN u.pa_probability >= :pa_thr AND u.has_prior_auth = 0
                         THEN 'Likely requires prior auth, none on file.' END), '') END,
            t.recommended_action = CASE WHEN t.recommended_action = 'AUTO_SUBMIT'
                 AND ((:cf_on = 1 AND JSON_VALUE(u.coding_result, '$.verdict') = 'FAIL')
                      OR (u.has_prior_auth = 0 AND (u.requires_prior_auth = 1 OR u.pa_probability >= :pa_thr)))
                 THEN 'REVIEW' ELSE t.recommended_action END
    ]], params)

    -- 2b) CMS NCCI procedure-to-procedure edits (reference/load_ncci.py): a line whose CPT is the column-2 code
    --     of an active edit with another line of the SAME patient, provider and date of service is denied by
    --     Medicare unless the edit allows a modifier (indicator 1) and an NCCI-associated modifier is present.
    --     Indicator 0 -> BLOCK (never payable together); indicator 1 without modifier -> AUTO_SUBMIT becomes REVIEW.
    --     Skipped when the edits are not loaded or the guardrail is OFF on Screen 8.
    local has_ncci = pquery([[SELECT 1 FROM ncci_ptp_edits WHERE FALSE]])
    if has_ncci and params.nc_on == 1 then
        query([[
            MERGE INTO claim_scores t
            USING (
                SELECT p.claim_id, x.mi, x.msg
                FROM (SELECT claim_id FROM claim_features_v WHERE ]] .. pred .. [[) p
                LEFT JOIN (
                    SELECT claim_id, mi, msg FROM (
                        SELECT b.claim_id, e.modifier_indicator AS mi,
                               'NCCI PTP edit: CPT ' || b.cpt_code || ' is bundled into CPT ' || a.cpt_code ||
                               ' (claim ' || a.claim_id || ', same patient, provider and date); ' ||
                               CASE e.modifier_indicator WHEN '0' THEN 'never payable together.'
                                    ELSE 'add an NCCI-associated modifier (59/XE/XS/XP/XU) only if distinct.' END AS msg,
                               ROW_NUMBER() OVER (PARTITION BY b.claim_id ORDER BY e.modifier_indicator, a.claim_id) AS rn
                        FROM claims b
                        JOIN claims a ON a.patient_id = b.patient_id AND a.provider_id = b.provider_id
                                     AND a.service_date = b.service_date AND a.claim_id <> b.claim_id
                        JOIN ncci_ptp_edits e ON e.column1_code = a.cpt_code AND e.column2_code = b.cpt_code
                                     AND b.service_date >= e.effective_date
                                     AND (e.deletion_date IS NULL OR b.service_date <= e.deletion_date)
                        WHERE b.claim_id IN (SELECT claim_id FROM claim_features_v WHERE ]] .. pred .. [[)
                          AND (e.modifier_indicator = '0'
                               OR (e.modifier_indicator = '1' AND (b.modifier IS NULL OR b.modifier NOT IN
                                   ('59','XE','XS','XP','XU','25','57','91','24','27','78','79','LT','RT',
                                    'E1','E2','E3','E4','F1','F2','F3','F4','F5','F6','F7','F8','F9','FA',
                                    'TA','T1','T2','T3','T4','T5','T6','T7','T8','T9','RC','LC','LD','LM','RI'))))
                    ) WHERE rn = 1
                ) x ON x.claim_id = p.claim_id
            ) u ON t.claim_id = u.claim_id
            WHEN MATCHED THEN UPDATE SET
                t.ncci_edit = u.msg,
                t.override_reason = CASE WHEN u.msg IS NULL THEN t.override_reason
                                         ELSE SUBSTR(TRIM(u.msg || ' ' || COALESCE(t.override_reason, '')), 1, 600) END,
                t.recommended_action = CASE WHEN u.mi = '0' THEN 'BLOCK'
                                            WHEN u.mi = '1' AND t.recommended_action = 'AUTO_SUBMIT' THEN 'REVIEW'
                                            ELSE t.recommended_action END
        ]], params)
    end

    -- 3) write the headline score back onto the claim
    query([[
        MERGE INTO claims c
        USING (SELECT claim_id, risk_score FROM claim_scores
               WHERE claim_id IN (SELECT claim_id FROM claim_features_v WHERE ]] .. pred .. [[)) u
        ON c.claim_id = u.claim_id
        WHEN MATCHED THEN UPDATE SET c.risk_score = u.risk_score
    ]], params)
end
/

-- EXECUTE SCRIPT shield_score_claims('PENDING');   -- pre-submit queue (default use)
-- EXECUTE SCRIPT shield_score_claims('ALL');       -- full back-score (analytics / model health)
CREATE OR REPLACE SCRIPT shield_score_claims(claim_status) RETURNS TABLE AS
    -- Callers (e.g. Dash Server) may have no current schema; table names below are unqualified.
    query([[OPEN SCHEMA STARTER_KIT]])
    import('STARTER_KIT.SHIELD_LIB', 'lib')
    local s = claim_status
    if s == null then s = 'PENDING' end
    if s == 'ALL' then lib.score('1=1', {}) else lib.score('status = :v', {v = s}) end

    local res = query([[
        SELECT sc.recommended_action, COUNT(*) AS claims, ROUND(AVG(sc.risk_score), 1) AS avg_risk_score,
               SUM(c.amount) AS billed_amount,
               SUM(CASE WHEN sc.coding_verdict = 'FAIL' THEN 1 ELSE 0 END) AS coding_fails,
               SUM(CASE WHEN sc.pa_probability >= 0.5 THEN 1 ELSE 0 END) AS likely_needs_pa,
               MAX(sc.model_version) AS model_version
        FROM claim_scores sc JOIN claims c ON c.claim_id = sc.claim_id
        WHERE (:s = 'ALL' OR c.status = :s)
        GROUP BY sc.recommended_action
        ORDER BY DECODE(sc.recommended_action, 'BLOCK', 1, 'REVIEW', 2, 3)
    ]], {s = s})
    local out = {}
    for i = 1, #res do
        out[i] = {res[i].RECOMMENDED_ACTION, res[i].CLAIMS, res[i].AVG_RISK_SCORE, res[i].BILLED_AMOUNT,
                  res[i].CODING_FAILS, res[i].LIKELY_NEEDS_PA, res[i].MODEL_VERSION}
    end
    exit(out, "recommended_action VARCHAR(12), claims DECIMAL(18,0), avg_risk_score DOUBLE, billed_amount DECIMAL(18,2), coding_fails DECIMAL(18,0), likely_needs_pa DECIMAL(18,0), model_version VARCHAR(20)")
/

-- -------------------------------------------------------------------------------------
-- 5. Pre-Submit Scoring Queue (Screen 2). No PHI: patient_id only, no names/DOB.
--    Coder persona: WHERE coder_id = :me
-- -------------------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_presubmit_queue AS
SELECT c.claim_id, c.service_date, c.payer_id, py.name AS payer_name, c.provider_id, pv.name AS provider_name,
       pv.specialty, c.coder_id, c.patient_id, c.cpt_code, c.modifier, c.icd10_code, c.amount,
       -- same formulas as claim_features_v, computed inline: joining the full feature view here made the
       -- queue compute features (incl. the eligibility match) for EVERY claim, ~3 s at 10M claims
       py.filing_limit_days - DAYS_BETWEEN(COALESCE(c.submit_date, CURRENT_DATE), c.service_date)
           AS days_left_to_filing_limit,
       sc.risk_score, sc.risk_band, sc.recommended_action, sc.top_factors,
       sc.pa_probability, CASE WHEN c.prior_auth_number IS NOT NULL THEN 1 ELSE 0 END AS has_prior_auth,
       sc.coding_verdict, sc.coding_result, sc.override_reason, sc.ncci_edit,
       sc.model_version, sc.scored_at
FROM claims c
JOIN payers py          ON py.payer_id = c.payer_id
JOIN providers pv       ON pv.provider_id = c.provider_id
LEFT JOIN claim_scores sc ON sc.claim_id = c.claim_id
WHERE c.status = 'PENDING';

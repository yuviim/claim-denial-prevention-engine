-- =====================================================================================
-- Claims Shield — Screen 3: per-claim explanation + what-if (PYSHIELD SET UDF)
--
-- denial_risk_explain(scenario, <32 feature columns>)
--   EMITS one row per model feature per scenario: exact TreeSHAP contribution (log-odds),
--   plus a '__base__' row carrying the model's expected value. SUM(contribution) over a
--   scenario = logit(P(denial)) for that scenario, so the app can draw an exact waterfall.
--
-- Scenarios let the caller ask "what if": pass the same claim several times with some
-- features overridden (e.g. has_prior_auth = 1) and a different scenario label.
-- Same CURRENT model + same shield_features.py as denial_risk_scorer -> identical numbers.
-- =====================================================================================
OPEN SCHEMA STARTER_KIT;

CREATE OR REPLACE PYSHIELD SET SCRIPT denial_risk_explain(
    scenario                   VARCHAR(40),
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
    coder_credential           VARCHAR(10)
)
EMITS (
    scenario        VARCHAR(40),
    feature         VARCHAR(100),
    feature_group   VARCHAR(40),
    group_label     VARCHAR(100),
    carc            VARCHAR(20),
    fix             VARCHAR(300),
    feature_value   VARCHAR(100),
    contribution    DOUBLE,
    model_version   VARCHAR(20)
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
        bst.set_param({"nthread": 1})
        names = spec["feature_names"]
        # which source column / category each model feature represents
        meta = []
        for n in names:
            if "__" in n:
                col, cat = n.split("__", 1)
                meta.append(("onehot", col, cat))
            elif n.endswith("_te"):
                meta.append(("te", n[:-3], None))
            else:
                meta.append(("num", n, None))
        _M.update(version=version, sf=sf, xgb=xgb, spec=spec, bst=bst, names=names, meta=meta)
    return _M


def _fmt(v):
    if isinstance(v, np.floating):
        v = float(v)
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    if isinstance(v, float):
        return ("%d" % v) if v.is_integer() else ("%.4g" % v)
    return str(v)[:100]


def run(ctx):
    m = _load()
    sf, xgb, spec, bst, names, meta = m["sf"], m["xgb"], m["spec"], m["bst"], m["names"], m["meta"]
    groups = [sf.feature_group(n) for n in names]
    info = [sf.GROUP_INFO.get(g, (g, "-", "")) for g in groups]
    while True:
        df = ctx.get_dataframe(num_rows=500)
        if df is None or len(df) == 0:
            break
        df.columns = [c.lower() for c in df.columns]
        X = sf.transform(df, spec)
        contribs = bst.predict(xgb.DMatrix(X, feature_names=names), pred_contribs=True)
        out = []
        for i in range(len(df)):
            row = df.iloc[i]
            scen = str(row["scenario"])
            out.append((scen, "__base__", "__base__", "Typical claim (model baseline)", "-", "", None,
                        float(contribs[i, -1]), m["version"]))
            for j, n in enumerate(names):
                kind, col, cat = meta[j]
                if kind == "num":
                    val = _fmt(X[i, j])
                elif kind == "te":
                    val = _fmt(row.get(col))
                else:
                    val = _fmt(row.get(col))   # the claim's actual category for this one-hot family
                label, carc, fix = info[j]
                out.append((scen, n, groups[j], label, carc, fix, val, float(contribs[i, j]), m["version"]))
        ctx.emit(pd.DataFrame(out, columns=["scenario", "feature", "feature_group", "group_label", "carc", "fix",
                                            "feature_value", "contribution", "model_version"]))
/

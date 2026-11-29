#!/usr/bin/env python3
"""
Claims Shield — Brick 5 verification.

1. Parity: ~500 claims (all statuses, incl. PENDING) are scored by the UDFs INSIDE Exasol and,
   independently, in this process with the same BucketFS artifacts. Results must match.
2. Throughput: each UDF scores all 50,000 claims.
3. Edge cases: NULL / unknown inputs must not crash the UDFs.

    .venv/bin/python udfs/test_udfs.py
"""
from __future__ import annotations

import json
import math
import sys
import time

import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
import xgboost as xgb

from shield_db import CODING_ARGS, DENIAL_RISK_ARGS, PRIOR_AUTH_ARGS, ROOT, connect

SAMPLE = "MOD(TO_NUMBER(SUBSTR(claim_id, 4)), 100) = 7"
STR_COLS = ["CLAIM_ID", "PATIENT_ID", "PAYER_ID", "PROVIDER_ID", "CODER_ID", "CPT_CODE", "MODIFIER",
            "ICD10_CODE", "PLACE_OF_SERVICE", "STATUS", "PAYER_TYPE", "SPECIALTY", "PLAN_TYPE",
            "CODER_CREDENTIAL", "DENIAL_CARC"]
failures = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name} {detail}")
    if not ok:
        failures.append(name)


def main():
    conn = connect()
    version = conn.execute("SELECT JSON_VALUE(coding_accuracy_checker('99213','I10',NULL,CURRENT_DATE,"
                           "'Family Medicine','CPC',0.03,5), '$.model_version')").fetchval()
    d = ROOT / "models" / version
    sys.path.insert(0, str(d))
    import shield_features as sf
    print(f"Model version in DB (CURRENT): {version}  |  local artifacts: {d}")

    # ---------------- 1. parity ----------------
    print("\n1. In-DB vs local parity")
    feats = conn.export_to_pandas(f"SELECT * FROM claim_features_v WHERE {SAMPLE}",
                                  callback_params={"dtype": {c: str for c in STR_COLS}})
    feats.columns = feats.columns.str.lower()
    feats = feats.set_index("claim_id", drop=False).sort_index()

    db_dr = conn.export_to_pandas(
        f"SELECT denial_risk_scorer({DENIAL_RISK_ARGS}) FROM claim_features_v WHERE {SAMPLE} GROUP BY IPROC()")
    db_dr.columns = db_dr.columns.str.lower()
    db_dr = db_dr.set_index("claim_id").sort_index()
    db_sc = conn.export_to_pandas(
        f"SELECT claim_id, prior_auth_predictor({PRIOR_AUTH_ARGS}) AS pa, "
        f"coding_accuracy_checker({CODING_ARGS}) AS coding FROM claim_features_v WHERE {SAMPLE}")
    db_sc.columns = db_sc.columns.str.lower()
    db_sc = db_sc.set_index("claim_id").sort_index()
    check("row counts", len(db_dr) == len(feats) == len(db_sc), f"({len(feats)} claims, "
          f"statuses {feats.status.value_counts().to_dict()})")

    # denial risk
    spec = json.loads((d / "denial_risk_spec.json").read_text())
    bst = xgb.Booster()
    bst.load_model(str(d / "denial_risk_xgb.ubj"))
    dm = xgb.DMatrix(sf.transform(feats, spec), feature_names=spec["feature_names"])
    local_score = np.round(bst.predict(dm) * 100, 2)
    local_factors = [json.dumps(f) for f in sf.top_risk_factors(bst.predict(dm, pred_contribs=True), spec)]
    diff = np.abs(local_score - db_dr.loc[feats.index, "risk_score"].to_numpy())
    check("denial_risk_scorer risk_score", diff.max() <= 0.01, f"(max |diff| {diff.max():.4f})")
    same_f = [json.loads(a) == json.loads(b) for a, b in zip(local_factors, db_dr.loc[feats.index, "top_factors"])]
    check("denial_risk_scorer top_factors", all(same_f), f"({sum(same_f)}/{len(same_f)} identical)")
    auto, block = feats.auto_submit_threshold.to_numpy(float), feats.block_threshold.to_numpy(float)
    local_action = np.where(local_score >= block, "BLOCK", np.where(local_score < auto, "AUTO_SUBMIT", "REVIEW"))
    check("denial_risk_scorer recommended_action",
          (local_action == db_dr.loc[feats.index, "recommended_action"].to_numpy()).all())

    # prior auth
    pspec = json.loads((d / "prior_auth_spec.json").read_text())
    lg = lgb.Booster(model_file=str(d / "prior_auth_lgbm.txt"))
    local_pa = lg.predict(sf.transform(feats, pspec))  # the batch path the notebook used
    diff = np.abs(local_pa - db_sc.loc[feats.index, "pa"].to_numpy())
    check("prior_auth_predictor", diff.max() < 1e-9, f"(max |diff| {diff.max():.2e})")

    # coding
    art = joblib.load(d / "coding_checker.joblib")
    cf = feats.copy()  # view-provided laterality flags (the UDF re-derives them)
    risk = art["pipeline"].predict_proba(sf.coding_frame(cf))[:, 1]
    mismatches = 0
    for (cid, r), p in zip(cf.iterrows(), risk):
        v = sf.coding_rule_violations(r.cpt_code, r.icd10_code, r.modifier, r.service_date, art["refs"])
        verdict = "FAIL" if any(x["severity"] == "FAIL" for x in v) else \
            "WARN" if v or p >= art["warn_threshold"] else "PASS"
        got = json.loads(db_sc.loc[cid, "coding"])
        if got["verdict"] != verdict or abs(got["coding_risk"] - round(p, 4)) > 1e-4 or \
                [x["rule"] for x in got["reasons"] if x["rule"] != "LEARNED_CODING_RISK"] != [x["rule"] for x in v]:
            mismatches += 1
    check("coding_accuracy_checker verdict/risk/rules", mismatches == 0, f"({mismatches} mismatches)")

    # ---------------- 2. throughput ----------------
    print("\n2. Throughput (all 50,000 claims)")
    for name, sql in [
        ("denial_risk_scorer (SET)",
         f"SELECT COUNT(*), AVG(risk_score) FROM (SELECT denial_risk_scorer({DENIAL_RISK_ARGS}) "
         f"FROM claim_features_v GROUP BY IPROC())"),
        ("prior_auth_predictor (SCALAR)",
         f"SELECT COUNT(*), AVG(prior_auth_predictor({PRIOR_AUTH_ARGS})) FROM claim_features_v"),
        ("coding_accuracy_checker (SCALAR)",
         f"SELECT COUNT(*), SUM(CASE WHEN JSON_VALUE(coding_accuracy_checker({CODING_ARGS}), '$.verdict') = 'FAIL' "
         f"THEN 1 ELSE 0 END) FROM claim_features_v"),
    ]:
        t = time.perf_counter()
        n, agg = conn.execute(sql).fetchone()
        dt = time.perf_counter() - t
        print(f"  {name:<34} {int(n):>6,} rows  {dt:6.1f}s  {n / dt:>8,.0f} rows/s   (agg={float(agg):.3f})")

    # ---------------- 3. edge cases ----------------
    print("\n3. NULL / unknown inputs")
    nulls = ", ".join(["NULL"] * 34)
    try:
        r = conn.execute(f"SELECT denial_risk_scorer({nulls.replace('NULL', CAST_ID, 1)}) FROM DUAL").fetchone()
        check("denial_risk_scorer all-NULL row", r is not None and 0 <= r[1] <= 100, f"-> score {r[1]}, {r[3]}")
    except Exception as e:  # noqa: BLE001
        check("denial_risk_scorer all-NULL row", False, str(e)[:200])
    for label, sql in [
        ("prior_auth_predictor unknown payer/cpt",
         "SELECT prior_auth_predictor('NEWPAYER', NULL, '99999', NULL, NULL, NULL, NULL, NULL, NULL)"),
        ("coding_accuracy_checker unknown codes",
         "SELECT coding_accuracy_checker('99999', 'XX.9', NULL, NULL, NULL, NULL, NULL, NULL)"),
        ("coding_accuracy_checker deleted code on DOS",
         "SELECT coding_accuracy_checker('99213', 'M54.5', NULL, DATE '2026-11-01', 'Family Medicine', 'CPC', 0.03, 5)"),
    ]:
        try:
            v = conn.execute(sql).fetchval()
            ok = v is not None and (not isinstance(v, float) or (0 <= v <= 1 and not math.isnan(v)))
            check(label, ok, f"-> {str(v)[:160]}")
        except Exception as e:  # noqa: BLE001
            check(label, False, str(e)[:200])

    conn.close()
    print("\nALL TESTS PASSED" if not failures else f"\nFAILED: {failures}")
    raise SystemExit(1 if failures else 0)


CAST_ID = "'CLM_NULLTEST'"

if __name__ == "__main__":
    main()

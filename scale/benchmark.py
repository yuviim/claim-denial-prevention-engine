#!/usr/bin/env python3
"""
Claims Shield — scale benchmark: the dashboards' OWN SQL on 50K (STARTER_KIT) vs 10M (SHIELD_SCALE) claims,
plus in-database ML scoring throughput.

* Every queries/**/*.sql of the hosted app is run unchanged except that fact/reference objects are re-pointed
  to SHIELD_SCALE (objects that don't exist there stay on STARTER_KIT); parameters from queries/sql_smoke.json.
  Query result cache OFF; 1 cold + 3 warm runs, median of warm reported.
* Scoring: the production denial-risk SET UDF + PA / coding SCALAR UDFs over N claims of SHIELD_SCALE,
  written to a scratch table (claims/sec).

    .venv/bin/python scale/benchmark.py [--score-claims 1000000] [--skip-scoring]
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect, split_sql  # noqa: E402

APP = ROOT / "dashboards/claims_shield_app"
S = "SHIELD_SCALE"
SKIP_DIRS = {"integrations", "logs"}                 # EHR federation / ops logs: not claim-volume dependent
SKIP_FILES = {"model_info.sql"}                       # reads a JSON file from BucketFS


def pyexasol_params(sql, params):
    """Dash Server uses pyexasol formatting ({x!s} etc.) - same as pyexasol.execute()."""
    return sql, params


def repoint(sql, scale_objects):
    def sub(m):
        obj = m.group(1).upper()
        return f"{S}.{m.group(1)}" if obj in scale_objects else m.group(0)
    return re.sub(r"STARTER_KIT\.(\w+)", sub, sql, flags=re.I)


def timed(c, sql, params, runs=3):
    t = time.perf_counter()
    st = c.execute(sql, params)
    rows = st.fetchall()
    cold = time.perf_counter() - t
    warm = []
    for _ in range(runs):
        t = time.perf_counter()
        c.execute(sql, params).fetchall()
        warm.append(time.perf_counter() - t)
    return cold * 1000, statistics.median(warm) * 1000, len(rows)


def ensure_queue_view(c):
    """v_presubmit_queue from the production DDL, created in SHIELD_SCALE."""
    stmts = split_sql((ROOT / "sql/04_udfs.sql").read_text())
    view = next(s for s in stmts if re.search(r"CREATE OR REPLACE VIEW\s+v_presubmit_queue", s, re.I))
    c.execute(f"OPEN SCHEMA {S}")
    c.execute(view)


def query_bench(c):
    params_all = json.loads((APP / "queries/sql_smoke.json").read_text())
    scale_objects = set(c.execute(
        f"SELECT object_name FROM EXA_ALL_OBJECTS WHERE root_name = '{S}'").fetchcol())
    n_small = c.execute("SELECT COUNT(*) FROM STARTER_KIT.CLAIMS").fetchval()
    n_big = c.execute(f"SELECT COUNT(*) FROM {S}.CLAIMS").fetchval()
    print(f"\nDashboard SQL: {n_small:,} claims (STARTER_KIT) vs {n_big:,} claims ({S}); "
          "result cache OFF; ms = median of 3 warm runs\n")
    print(f"{'query':<44} {'50K ms':>8} {'10M ms':>8} {'10M cold':>9} {'x data':>7} {'x time':>7}")
    out = []
    for f in sorted((APP / "queries").rglob("*.sql")):
        rel = f.relative_to(APP).as_posix()
        if f.parent.name in SKIP_DIRS or f.name in SKIP_FILES:
            continue
        sql = f.read_text()
        params = params_all.get(rel, {})
        try:
            _, small, _ = timed(c, sql, params)
            cold, big, nrows = timed(c, repoint(sql, scale_objects), params)
        except Exception as e:
            print(f"{rel[8:]:<44} ERROR {str(e).splitlines()[0][:80] if str(e) else e!r}")
            continue
        out.append({"query": rel, "ms_50k": round(small, 1), "ms_10m": round(big, 1), "ms_10m_cold": round(cold, 1),
                    "rows": nrows})
        print(f"{rel[8:]:<44} {small:>8.0f} {big:>8.0f} {cold:>9.0f} {n_big / n_small:>6.0f}x {big / max(small, 1):>6.1f}x",
              flush=True)
    return out, n_small, n_big


SCORER_COLS = """claim_id, days_to_submit, days_left_to_filing_limit, is_filing_late, filing_limit_days,
    requires_prior_auth, has_prior_auth, is_pa_missing, is_dx_cpt_valid, is_invalid_icd,
    laterality_required, is_modifier_missing, is_laterality_conflict, is_em_level5,
    is_low_value_procedure, is_eligibility_gap, copay, deductible_remaining,
    coder_years_experience, coder_error_rate, log_amount, is_high_dollar, units, patient_age,
    provider_id, payer_id, payer_type, cpt_code, specialty, plan_type, place_of_service,
    coder_credential, auto_submit_threshold, block_threshold"""


def scoring_bench(c, n_claims):
    reps = max(1, n_claims // 50000)
    where = f"SUBSTR(claim_id, 2, 3) <= '{reps:03d}'"
    n = c.execute(f"SELECT COUNT(*) FROM {S}.CLAIMS WHERE {where}").fetchval()
    print(f"\nIn-database scoring of {n:,} claims ({S}.CLAIM_FEATURES_V -> PYSHIELD UDFs, 2 vCPU VM)")
    res = {"claims": n}
    for label, group in (("denial_risk_scorer, 1 UDF instance (GROUP BY IPROC())", "IPROC()"),
                         ("denial_risk_scorer, 2 parallel instances", "IPROC(), MOD(CAST(SUBSTR(claim_id, 5) AS DECIMAL(12,0)), 2)")):
        t = time.perf_counter()
        c.execute(f"""CREATE OR REPLACE TABLE {S}.BENCH_RISK AS
                      SELECT STARTER_KIT.denial_risk_scorer({SCORER_COLS})
                      FROM {S}.CLAIM_FEATURES_V WHERE {where} GROUP BY {group}""")
        dt = time.perf_counter() - t
        got = c.execute(f"SELECT COUNT(*) FROM {S}.BENCH_RISK").fetchval()
        print(f"  {label:<62} {dt:7.1f}s  {got / dt:>9,.0f} claims/s  ({got:,} scored)", flush=True)
        res[label] = {"seconds": round(dt, 1), "claims_per_s": round(got / dt)}
    t = time.perf_counter()
    c.execute(f"""CREATE OR REPLACE TABLE {S}.BENCH_GUARD AS
                  SELECT claim_id,
                         STARTER_KIT.prior_auth_predictor(payer_id, payer_type, cpt_code, plan_type, place_of_service,
                                                          specialty, amount, units, patient_age) AS pa_probability,
                         STARTER_KIT.coding_accuracy_checker(cpt_code, icd10_code, modifier, service_date, specialty,
                                                             coder_credential, coder_error_rate,
                                                             coder_years_experience) AS coding_result
                  FROM {S}.CLAIM_FEATURES_V WHERE {where}""")
    dt = time.perf_counter() - t
    print(f"  {'prior_auth_predictor + coding_accuracy_checker (SCALAR)':<62} {dt:7.1f}s  {n / dt:>9,.0f} claims/s",
          flush=True)
    res["pa_and_coding"] = {"seconds": round(dt, 1), "claims_per_s": round(n / dt)}
    c.execute(f"DROP TABLE IF EXISTS {S}.BENCH_RISK")
    c.execute(f"DROP TABLE IF EXISTS {S}.BENCH_GUARD")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--score-claims", type=int, default=1000000)
    ap.add_argument("--skip-scoring", action="store_true")
    ap.add_argument("--skip-queries", action="store_true")
    args = ap.parse_args()
    c = connect()
    c.execute("ALTER SESSION SET QUERY_CACHE = 'OFF'")
    ensure_queue_view(c)
    result = {}
    if not args.skip_queries:
        result["queries"], result["claims_small"], result["claims_big"] = query_bench(c)
    if not args.skip_scoring:
        result["scoring"] = scoring_bench(c, args.score_claims)
    (ROOT / "scale/results.json").write_text(json.dumps(result, indent=2) + "\n")
    print("\nresults -> scale/results.json")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Claims Shield — build a 10M-claim scale dataset IN Exasol (schema SHIELD_SCALE), leaving the demo untouched.

Fact tables (CLAIMS, CLAIM_SCORES, DENIAL_HISTORY) are replicated R times from STARTER_KIT with
  * new claim IDs   'S' || replica(3) || original numeric part      (12 chars, fits VARCHAR(12))
  * shifted dates   every date of a replica moves by the same offset (-14..+13 days), so filing-lag,
                    appeal-window and denial-timing features stay internally consistent
  * jittered amounts (x0.85..x1.15, deterministic per replica)
Reference tables are views onto STARTER_KIT, so claim_features_v and the scoring UDFs run unchanged.
Patients / eligibility are shared, so every replica still matches its coverage episodes.

    .venv/bin/python scale/build_scale.py --replicas 200          # ~10M claims
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect, split_sql  # noqa: E402

S, SRC = "SHIELD_SCALE", "STARTER_KIT"
REFERENCE = ["PAYERS", "PAYER_RULES", "CPT_ICD_CROSSWALK", "CODE_REFERENCE", "PROVIDERS", "CODERS", "PATIENTS",
             "ELIGIBILITY", "CARC_REFERENCE", "SHIELD_SETTINGS"]
DATE_COLS = {"SERVICE_DATE", "SUBMIT_DATE", "ADJUDICATION_DATE", "DENIAL_DATE", "APPEAL_DEADLINE",
             "APPEAL_SUBMITTED_DATE", "APPEAL_RESOLVED_DATE"}
MONEY_COLS = {"AMOUNT", "PAID_AMOUNT", "DENIED_AMOUNT", "RECOVERY_AMOUNT"}


def columns(c, table):
    return c.execute("SELECT column_name FROM EXA_ALL_COLUMNS WHERE column_schema = {s} AND column_table = {t} "
                     "ORDER BY column_ordinal_position", {"s": SRC, "t": table}).fetchcol()


def expr(col):
    if col == "CLAIM_ID":
        return "'S' || LPAD(TO_CHAR(g.r), 3, '0') || SUBSTR(x.claim_id, 4)"
    if col in DATE_COLS:
        return f"ADD_DAYS(x.{col}, MOD(g.r * 7, 28) - 14)"
    if col in MONEY_COLS:
        return f"ROUND(x.{col} * (0.85 + MOD(g.r * 13, 31) / 100.0), 2)"
    return f"x.{col}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--replicas", type=int, default=200)
    ap.add_argument("--batch", type=int, default=25, help="replicas per INSERT")
    args = ap.parse_args()
    c = connect()
    t_all = time.perf_counter()
    c.execute(f"CREATE SCHEMA IF NOT EXISTS {S}")
    c.execute(f"OPEN SCHEMA {S}")
    for ref in REFERENCE:
        c.execute(f"CREATE OR REPLACE VIEW {S}.{ref} AS SELECT * FROM {SRC}.{ref}")
    print(f"reference views: {', '.join(REFERENCE)}")

    for table in ("CLAIMS", "CLAIM_SCORES", "DENIAL_HISTORY"):
        c.execute(f"CREATE OR REPLACE TABLE {S}.{table} LIKE {SRC}.{table}")
        cols = columns(c, table)
        col_list = ", ".join(cols)
        sel = ", ".join(expr(col) for col in cols)
        for start in range(1, args.replicas + 1, args.batch):
            end = min(start + args.batch - 1, args.replicas)
            t = time.perf_counter()
            st = c.execute(f"""
                INSERT INTO {S}.{table} ({col_list})
                SELECT {sel}
                FROM {SRC}.{table} x
                CROSS JOIN (SELECT LEVEL + {start - 1} AS r FROM DUAL CONNECT BY LEVEL <= {end - start + 1}) g
                WHERE x.claim_id LIKE 'CLM0%'""")
            print(f"  {table:<15} replicas {start:>3}-{end:<3} +{st.rowcount():>10,} rows "
                  f"in {time.perf_counter() - t:6.1f}s", flush=True)
        n = c.execute(f"SELECT COUNT(*) FROM {S}.{table}").fetchval()
        print(f"{table}: {n:,} rows")

    # feature view: the production definition, re-pointed at SHIELD_SCALE (reference views above)
    view_sql = (ROOT / "sql/02_claim_features.sql").read_text()
    stmts = [s for s in split_sql(view_sql) if re.match(r"\s*CREATE OR REPLACE VIEW", s, re.I)]
    c.execute(f"OPEN SCHEMA {S}")
    c.execute(stmts[0])
    c.execute(f"ANALYZE DATABASE ESTIMATE STATISTICS")
    size = c.execute(f"SELECT ROUND(SUM(raw_object_size) / 1e9, 2), ROUND(SUM(mem_object_size) / 1e9, 2) "
                     f"FROM EXA_DBA_OBJECT_SIZES WHERE root_name = '{S}' AND object_type = 'TABLE'").fetchone()
    print(f"\nSHIELD_SCALE built in {time.perf_counter() - t_all:.0f}s: raw {size[0]} GB, "
          f"compressed in Exasol {size[1]} GB")


if __name__ == "__main__":
    main()

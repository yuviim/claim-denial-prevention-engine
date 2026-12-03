#!/usr/bin/env python3
"""
Claims Shield — create schema and bulk-load the synthetic CSVs into Exasol (non-interactive).

Uses the Starter Kit's sys credentials file by default. Runs:
  sql/01_schema.sql -> IMPORT each CSV (pyexasol HTTP transport) -> sql/02_claim_features.sql

    python load_to_exasol.py                 # defaults: 127.0.0.1:8563, schema STARTER_KIT, ../data
    EXA_DSN=... EXA_USER=... EXA_PASSWORD=... python load_to_exasol.py
"""
from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import pandas as pd
import pyexasol

ROOT = Path(__file__).resolve().parent.parent
PW_FILE = Path.home() / ".exasol-starter-kit/credentials/personal_sys_password"

# load order is irrelevant (FKs are DISABLED) but parents-first reads better in logs
TABLES = ["payers", "payer_rules", "coders", "providers", "patients", "eligibility",
          "code_reference", "cpt_icd_crosswalk", "claims", "denial_history"]


def run_sql_file(conn, path: Path):
    sql = re.sub(r"--[^\n]*", "", path.read_text())           # strip comments
    for stmt in (s.strip() for s in sql.split(";")):
        if stmt:
            conn.execute(stmt)
    print(f"  ran {path.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data"))
    ap.add_argument("--schema", default="STARTER_KIT")
    args = ap.parse_args()

    conn = pyexasol.connect(
        dsn=os.getenv("EXA_DSN", "127.0.0.1:8563"),
        user=os.getenv("EXA_USER", "sys"),
        password=os.getenv("EXA_PASSWORD") or PW_FILE.read_text().strip(),
        encryption=True,
        websocket_sslopt={"cert_reqs": 0},  # Starter Kit uses a self-signed cert
        compression=True,
    )
    print("Creating schema objects")
    # Re-runnable: later setup steps add tables (scores, actions, letters) with foreign keys to these core
    # tables, and Exasol refuses CREATE OR REPLACE on a referenced table. Drop the core tables first,
    # removing those (documentation-only, DISABLEd) foreign keys with them.
    for t in ("denial_history", "claims", "cpt_icd_crosswalk", "code_reference", "eligibility", "patients",
              "providers", "coders", "payer_rules", "payers"):
        conn.execute(f"DROP TABLE IF EXISTS {args.schema}.{t} CASCADE CONSTRAINTS")
    run_sql_file(conn, ROOT / "sql/01_schema.sql")
    conn.open_schema(args.schema)

    print("Loading CSVs")
    for t in TABLES:
        df = pd.read_csv(Path(args.data) / f"{t}.csv", dtype=str, keep_default_na=False)
        # pandas writes booleans as True/False; send 1/0 so Exasol's BOOLEAN parse is unambiguous
        for col in df.columns:
            if set(df[col].unique()) <= {"True", "False"}:
                df[col] = df[col].map({"True": "1", "False": "0"})
        df = df.replace("", None)
        conn.execute(f"TRUNCATE TABLE {t}")
        conn.import_from_pandas(df, t, import_params={"columns": list(df.columns)})
        n = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchval()
        print(f"  {t:<20} {n:>7,} rows")

    print("Building feature layer")
    run_sql_file(conn, ROOT / "sql/02_claim_features.sql")
    n = conn.execute("SELECT COUNT(*) FROM claim_features").fetchval()
    print(f"  claim_features       {n:>7,} rows")
    conn.close()


if __name__ == "__main__":
    main()

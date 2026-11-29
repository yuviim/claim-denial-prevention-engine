#!/usr/bin/env python3
"""
Claims Shield — deploy federation (Exasol virtual schema EHR over the PostgreSQL EHR).

    .venv/bin/python federation/deploy_federation.py
    EHR_JDBC_URL='jdbc:postgresql://<neon-host>/ehr?sslmode=require' EHR_USER=... \
        .venv/bin/python federation/deploy_federation.py      # point at Neon instead

Creates the CONNECTION from the credentials file (secret never in Git), runs
federation/sql/10_federation.sql, grants:
  * CLAIMS_SHIELD_APP : SELECT on the three federated views (dashboards)
  * CLAIMS_SHIELD_ASK : SELECT on the same views (Ask Shield / MCP) - not on EHR itself, so
                        member IDs in EHR.PATIENT_COVERAGE stay out of reach.
and runs a smoke test that shows the push-down.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect, split_sql  # noqa: E402

CRED = Path.home() / ".exasol-starter-kit/credentials"
JDBC_URL = os.getenv("EHR_JDBC_URL", "jdbc:postgresql://10.88.0.1:5432/ehr")
USER = os.getenv("EHR_USER", "exasol_reader")
VIEWS = ["V_EHR_AUTH_MATCH", "V_EHR_CLAIM_DOCS", "V_EHR_COVERAGE_CHECK"]


def main():
    pw = os.getenv("EHR_PASSWORD") or (CRED / "ehr_postgres_reader_password").read_text().strip()
    c = connect()
    stmts = split_sql((ROOT / "federation/sql/10_federation.sql").read_text())
    # adapter script first, then the connection, then the rest
    c.execute(stmts[0]); c.execute(stmts[1])
    c.execute("CREATE OR REPLACE CONNECTION EHR_PG_CONNECTION TO {url} USER {u} IDENTIFIED BY {p}",
              {"url": JDBC_URL, "u": USER, "p": pw})
    print(f"  ok: CONNECTION EHR_PG_CONNECTION -> {JDBC_URL} as {USER}")
    if c.execute("SELECT COUNT(*) FROM EXA_ALL_VIRTUAL_SCHEMAS WHERE SCHEMA_NAME = 'EHR'").fetchval():
        c.execute("DROP VIRTUAL SCHEMA EHR CASCADE")   # switching from option B (JDBC VS) to A (UDF views)
        print("  ok: dropped virtual schema EHR (option B)")
    for s in stmts[2:]:
        c.execute(s)
        print("  ok:", " ".join(s.split()[:5])[:80])
    # app + Ask users: the PHI-free federated tables and insight views (never EHR.PATIENT_COVERAGE)
    for user in ("CLAIMS_SHIELD_APP", "CLAIMS_SHIELD_ASK"):
        for obj in ["EHR.PRIOR_AUTHORIZATIONS", "EHR.CLINICAL_DOCUMENTS"] + [f"STARTER_KIT.{v}" for v in VIEWS]:
            c.execute(f"GRANT SELECT ON {obj} TO {user}")
    print("  ok: granted EHR.PRIOR_AUTHORIZATIONS, EHR.CLINICAL_DOCUMENTS + V_EHR_* views to app and Ask users")

    print("\nEHR objects:", c.execute("SELECT VIEW_NAME FROM EXA_ALL_VIEWS WHERE VIEW_SCHEMA = 'EHR' ORDER BY 1").fetchcol())
    n = c.execute("SELECT COUNT(*) FROM EHR.PRIOR_AUTHORIZATIONS WHERE STATUS = 'APPROVED'").fetchval()
    print(f"EHR approved auths (live from PostgreSQL): {n:,}")
    for v in VIEWS:
        print(f"{v}: {c.execute(f'SELECT COUNT(*) FROM STARTER_KIT.{v}').fetchval():,} rows")
    print("pending claims with an approved EHR auth not on the claim:",
          c.execute("SELECT COUNT(DISTINCT claim_id) FROM STARTER_KIT.V_EHR_AUTH_MATCH "
                    "WHERE claim_status = 'PENDING' AND approved_auth_not_on_claim").fetchval())
    print("pending claims billed to a payer the EHR doesn't show on DOS:",
          c.execute("SELECT COUNT(*) FROM STARTER_KIT.V_EHR_COVERAGE_CHECK WHERE coverage_status <> 'OK'").fetchval())


if __name__ == "__main__":
    main()

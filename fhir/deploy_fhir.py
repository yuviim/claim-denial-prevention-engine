#!/usr/bin/env python3
"""
Claims Shield — deploy the FHIR landing zone and its least-privilege sync user.

  CLAIMS_SHIELD_FHIR : SELECT on STARTER_KIT.CLAIMS (which patients to sync), INSERT/DELETE/UPDATE on FHIR.*
                       landing tables, EXECUTE SHIELD_LOG_EVENT + INSERT SHIELD_LOG (structured logs). Nothing else.
  CLAIMS_SHIELD_APP / CLAIMS_SHIELD_ASK : SELECT on FHIR tables + views (no PHI stored there by design).
Password generated once into ~/.exasol-starter-kit/credentials/claims_shield_fhir_password (600).

    .venv/bin/python fhir/deploy_fhir.py
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect, split_sql  # noqa: E402

USER = "CLAIMS_SHIELD_FHIR"
PW = Path.home() / ".exasol-starter-kit/credentials/claims_shield_fhir_password"
TABLES = ["SYNC_RUNS", "PATIENT_LINK", "COVERAGE", "PREAUTH", "DOCUMENT"]
VIEWS = ["V_AUTH_MATCH", "V_COVERAGE_CHECK"]


def main():
    c = connect()
    for stmt in split_sql((ROOT / "fhir/sql/fhir_schema.sql").read_text()):
        c.execute(stmt)
    print(f"  ok: schema FHIR: {', '.join(TABLES + VIEWS)}")
    if not c.execute("SELECT COUNT(*) FROM EXA_DBA_USERS WHERE USER_NAME = {u}", {"u": USER}).fetchval():
        if not PW.exists():
            fd = os.open(PW, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(24) + "\n")
        c.execute(f'CREATE USER {USER} IDENTIFIED BY "{PW.read_text().strip()}"')
        print(f"  ok: created user {USER}")
    c.execute(f"GRANT CREATE SESSION TO {USER}")
    c.execute(f"GRANT SELECT ON STARTER_KIT.CLAIMS TO {USER}")
    c.execute(f"GRANT EXECUTE ON STARTER_KIT.SHIELD_LOG_EVENT TO {USER}")
    c.execute(f"GRANT INSERT ON STARTER_KIT.SHIELD_LOG TO {USER}")
    for t in TABLES:
        c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON FHIR.{t} TO {USER}")
    for reader in ("CLAIMS_SHIELD_APP", "CLAIMS_SHIELD_ASK"):
        for obj in TABLES + VIEWS:
            c.execute(f"GRANT SELECT ON FHIR.{obj} TO {reader}")
    print(f"  ok: {USER} grants; app + Ask users can read FHIR.*")


if __name__ == "__main__":
    main()

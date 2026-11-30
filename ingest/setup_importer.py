#!/usr/bin/env python3
"""
FirstPass — set up file import. Idempotent.

  CLAIMS_SHIELD_IMPORTER  used ONLY by the local import service (ingest/ingest_service.py):
     SELECT  reference data needed to match records (payers, providers, eligibility member IDs, code reference,
             claims, import tables)
     INSERT/UPDATE CLAIMS, DENIAL_HISTORY; INSERT import tables; structured logs. No DDL, no PATIENTS access.
  App + Ask users: SELECT on IMPORT_BATCHES / REMIT_ADJUSTMENTS (no PHI: file name, hash, counts, codes, amounts).

    .venv/bin/python ingest/setup_importer.py
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect, split_sql  # noqa: E402

USER = "CLAIMS_SHIELD_IMPORTER"
PW = Path.home() / ".exasol-starter-kit/credentials/claims_shield_importer_password"
S = "STARTER_KIT"


def main():
    c = connect()
    for st in split_sql((ROOT / "ingest/sql/15_import.sql").read_text()):
        c.execute(st)
    if not PW.exists():
        fd = os.open(PW, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(24) + "\n")
    if not c.execute("SELECT COUNT(*) FROM EXA_DBA_USERS WHERE USER_NAME = {u}", {"u": USER}).fetchval():
        c.execute(f'CREATE USER {USER} IDENTIFIED BY "{PW.read_text().strip()}"')
    c.execute(f"GRANT CREATE SESSION TO {USER}")
    grants = {"PAYERS": "SELECT", "PROVIDERS": "SELECT", "ELIGIBILITY": "SELECT", "CODE_REFERENCE": "SELECT",
              "CLAIMS": "SELECT, INSERT, UPDATE", "DENIAL_HISTORY": "SELECT, INSERT, UPDATE",
              "IMPORT_BATCHES": "SELECT, INSERT", "IMPORT_CLAIM_MAP": "SELECT, INSERT",
              "REMIT_ADJUSTMENTS": "SELECT, INSERT", "SHIELD_LOG": "INSERT"}
    for t, p in grants.items():
        c.execute(f"GRANT {p} ON {S}.{t} TO {USER}")
    c.execute(f"GRANT EXECUTE ON {S}.SHIELD_LOG_EVENT TO {USER}")
    for reader in ("CLAIMS_SHIELD_APP", "CLAIMS_SHIELD_ASK"):
        for t in ("IMPORT_BATCHES", "REMIT_ADJUSTMENTS"):
            c.execute(f"GRANT SELECT ON {S}.{t} TO {reader}")
    c.execute(f"GRANT SELECT ON {S}.IMPORT_CLAIM_MAP TO CLAIMS_SHIELD_APP")
    print(f"ok: import tables; {USER} ({', '.join(f'{t}:{p}' for t, p in grants.items())})")


if __name__ == "__main__":
    main()

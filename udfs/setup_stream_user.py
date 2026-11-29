#!/usr/bin/env python3
"""
Claims Shield — database user for the Kafka stream processor (CLAIMS_SHIELD_STREAM) + log grants.

Stream processor needs exactly:
  SELECT on schema STARTER_KIT        (feature view + scoring reads)
  INSERT, UPDATE on CLAIMS            (MERGE of incoming 837P claims, idempotent on claim_id)
  INSERT on STREAM_INGEST             (Kafka lineage)
  INSERT, UPDATE on CLAIM_SCORES      (scoring MERGE)
  EXECUTE on the PYSHIELD UDFs, SHIELD_LIB, SHIELD_SCORE_STREAM_BATCH, SHIELD_LOG_EVENT
App user additionally gets EXECUTE on SHIELD_LOG_EVENT (its only way to write logs).
Password is generated once into ~/.exasol-starter-kit/credentials/claims_shield_stream_password (600).
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from shield_db import connect  # noqa: E402

USER = "CLAIMS_SHIELD_STREAM"
SCHEMA = "STARTER_KIT"
PW_FILE = Path.home() / ".exasol-starter-kit/credentials/claims_shield_stream_password"
EXECUTE_ON = ["DENIAL_RISK_SCORER", "PRIOR_AUTH_PREDICTOR", "CODING_ACCURACY_CHECKER", "SHIELD_LIB",
              "SHIELD_SCORE_STREAM_BATCH", "SHIELD_LOG_EVENT",
              "SHIELD_EVALUATE_ALERTS"]
TABLE_GRANTS = {"CLAIMS": "INSERT, UPDATE", "STREAM_INGEST": "INSERT", "CLAIM_SCORES": "INSERT, UPDATE",
                "SHIELD_LOG": "INSERT", "ALERT_RULES": "UPDATE", "ALERT_EVENTS": "INSERT, UPDATE"}  # alert dispatcher   # scripts run with the CALLER's rights -> table grant needed


def apply(conn=None, quiet=False) -> None:
    own = conn is None
    conn = conn or connect()
    if not conn.execute("SELECT COUNT(*) FROM EXA_DBA_USERS WHERE USER_NAME = {u}", {"u": USER}).fetchval():
        if not PW_FILE.exists():
            fd = os.open(PW_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(24) + "\n")
        conn.execute(f'CREATE USER {USER} IDENTIFIED BY "{PW_FILE.read_text().strip()}"')
        print(f"created user {USER} (password in {PW_FILE})")
    conn.execute(f"GRANT CREATE SESSION TO {USER}")
    conn.execute(f"GRANT SELECT ON SCHEMA {SCHEMA} TO {USER}")
    for obj in EXECUTE_ON:
        conn.execute(f"GRANT EXECUTE ON {SCHEMA}.{obj} TO {USER}")
    for table, privs in TABLE_GRANTS.items():
        conn.execute(f"GRANT {privs} ON {SCHEMA}.{table} TO {USER}")
    conn.execute(f"GRANT EXECUTE ON {SCHEMA}.SHIELD_LOG_EVENT TO CLAIMS_SHIELD_APP")
    conn.execute(f"GRANT INSERT ON {SCHEMA}.SHIELD_LOG TO CLAIMS_SHIELD_APP")
    # Ask Shield may read logs (no PHI in logs by design: claim IDs, codes, timings, tokens only)
    conn.execute(f"GRANT SELECT ON {SCHEMA}.SHIELD_LOG TO CLAIMS_SHIELD_ASK")
    conn.execute(f"GRANT SELECT ON {SCHEMA}.STREAM_INGEST TO CLAIMS_SHIELD_ASK")
    if not quiet:
        print(f"{USER}: SELECT on schema, INSERT/UPDATE CLAIMS, INSERT STREAM_INGEST, INSERT/UPDATE CLAIM_SCORES, "
              f"EXECUTE {', '.join(EXECUTE_ON)}")
    if own:
        conn.close()


if __name__ == "__main__":
    apply()

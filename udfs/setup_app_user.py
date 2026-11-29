#!/usr/bin/env python3
"""
Claims Shield — least-privilege database user for the Dash Server app.

    .venv/bin/python udfs/setup_app_user.py      # create user if missing + (re)apply grants

Exasol scripts run with the caller's privileges, so the app user needs table rights for
what shield_claim_action / shield_score_claims / shield_bulk_submit do - and nothing more:

    SELECT              ON SCHEMA STARTER_KIT          (dashboards read everything)
    EXECUTE             ON the 3 PYSHIELD UDFs + 4 Lua scripts below
    UPDATE              ON claims                       (status, fixes, risk_score)
    INSERT, UPDATE      ON claim_scores                 (MERGE from scoring)
    INSERT              ON claim_actions                (audit log)

No DELETE anywhere, no DDL, nothing on payers / payer_rules / reference tables, and no
EXECUTE on shield_demo_reset (admin only).

The password is generated once and stored like the Starter Kit's own credentials
(~/.exasol-starter-kit/credentials/claims_shield_app_password, mode 600). It is never printed.
CREATE OR REPLACE on a table/script drops its grants, so deploy_udfs.py re-runs this.
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from shield_db import connect  # noqa: E402

USER = "CLAIMS_SHIELD_APP"
PW_FILE = Path.home() / ".exasol-starter-kit/credentials/claims_shield_app_password"
SCHEMA = "STARTER_KIT"
EXECUTE_ON = ["DENIAL_RISK_SCORER", "DENIAL_RISK_EXPLAIN", "PRIOR_AUTH_PREDICTOR", "CODING_ACCURACY_CHECKER",
              "SHIELD_LIB", "SHIELD_SCORE_CLAIMS", "SHIELD_CLAIM_ACTION", "SHIELD_BULK_SUBMIT",
              "SHIELD_SAVE_LETTER", "SHIELD_APPEAL_ACTION",
              "MODEL_INFO", "FEATURE_DRIFT", "SHIELD_SET_PAYER_RULE", "SHIELD_SET_FILING_LIMIT",
              "SHIELD_SET_SETTING", "SHIELD_SET_ALERT_RULE", "SHIELD_EVALUATE_ALERTS", "SHIELD_ACK_ALERTS"]
TABLE_GRANTS = {"PAYER_RULES": "UPDATE", "PAYERS": "UPDATE", "SHIELD_SETTINGS": "UPDATE",   # Screen 8
                "RULE_CHANGES": "INSERT", "ALERT_RULES": "UPDATE", "ALERT_EVENTS": "INSERT, UPDATE",
                "CLAIMS": "UPDATE", "CLAIM_SCORES": "INSERT, UPDATE", "CLAIM_ACTIONS": "INSERT",
                "APPEAL_LETTERS": "INSERT", "DENIAL_HISTORY": "UPDATE"}


def ensure_password() -> str:
    if PW_FILE.exists():
        return PW_FILE.read_text().strip()
    pw = secrets.token_urlsafe(24)
    PW_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(PW_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(pw + "\n")
    return pw


def apply(conn=None, quiet=False) -> None:
    own = conn is None
    conn = conn or connect()
    exists = conn.execute("SELECT COUNT(*) FROM EXA_DBA_USERS WHERE USER_NAME = {u}", {"u": USER}).fetchval()
    if not exists:
        pw = ensure_password()
        conn.execute(f'CREATE USER {USER} IDENTIFIED BY "{pw}"')
        print(f"created user {USER} (password in {PW_FILE})")
    conn.execute(f"GRANT CREATE SESSION TO {USER}")
    conn.execute(f"GRANT SELECT ON SCHEMA {SCHEMA} TO {USER}")
    for obj in EXECUTE_ON:
        conn.execute(f"GRANT EXECUTE ON {SCHEMA}.{obj} TO {USER}")
    for table, privs in TABLE_GRANTS.items():
        conn.execute(f"GRANT {privs} ON {SCHEMA}.{table} TO {USER}")
    if not quiet:
        rows = conn.execute("""SELECT OBJECT_NAME, LISTAGG(PRIVILEGE, ',') WITHIN GROUP (ORDER BY PRIVILEGE)
                               FROM EXA_DBA_OBJ_PRIVS WHERE GRANTEE = {u} GROUP BY OBJECT_NAME ORDER BY 1""",
                            {"u": USER}).fetchall()
        print(f"grants for {USER}:")
        for name, privs in rows:
            print(f"  {name:<26} {privs}")
    if own:
        conn.close()


if __name__ == "__main__":
    apply()

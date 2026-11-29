#!/usr/bin/env python3
"""
Claims Shield — database user for Ask Shield (natural-language questions via the Exasol MCP server).

The Exasol MCP server runs as CLAIMS_SHIELD_ASK, so whatever SQL the LLM writes is limited BY THE
DATABASE, not by the prompt:
  * read-only: SELECT grants only (and the MCP server runs with enable_write_query=false)
  * no PHI: no access to PATIENTS (names, DOB, MRN, ZIP) or ELIGIBILITY (member IDs)
  * PHI-safe replacements (views run with owner rights, so no base-table grant is needed):
      V_COVERAGE                eligibility without member_id
      V_CLAIM_FEATURES_SAFE     claim_features_v with patient_age capped at 90 (HIPAA Safe Harbor:
                                ages over 89 are identifiers)

    .venv/bin/python udfs/setup_ask_user.py
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from shield_db import connect  # noqa: E402

USER = "CLAIMS_SHIELD_ASK"
SCHEMA = "STARTER_KIT"
PW_FILE = Path.home() / ".exasol-starter-kit/credentials/claims_shield_ask_password"
READABLE = ["ALERT_EVENTS", "ALERT_RULES", "RULE_CHANGES", "SHIELD_SETTINGS", "APPEAL_LETTERS", "CARC_REFERENCE", "CLAIMS", "CLAIM_ACTIONS", "CLAIM_SCORES", "CODERS", "CODE_REFERENCE",
            "CPT_ICD_CROSSWALK", "DENIAL_HISTORY", "PAYERS", "PAYER_RULES", "PROVIDERS", "V_PRESUBMIT_QUEUE",
            "V_COVERAGE", "V_CLAIM_FEATURES_SAFE"]
NOT_READABLE = ["PATIENTS", "ELIGIBILITY", "CLAIM_FEATURES", "CLAIM_FEATURES_V"]


def _password() -> str:
    if PW_FILE.exists():
        return PW_FILE.read_text().strip()
    pw = secrets.token_urlsafe(24)
    fd = os.open(PW_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(pw + "\n")
    return pw


def apply(conn=None, quiet=False) -> None:
    own = conn is None
    conn = conn or connect()
    # PHI-safe views (rebuilt every run so new claim_features_v columns are picked up)
    conn.execute(f"""CREATE OR REPLACE VIEW {SCHEMA}.V_COVERAGE AS
        SELECT patient_id, payer_id, plan_type, effective_date, term_date, copay, deductible_remaining
        FROM {SCHEMA}.ELIGIBILITY
        COMMENT IS 'Patient coverage episodes without member IDs (PHI-safe).'""")
    cols = conn.execute("""SELECT COLUMN_NAME FROM EXA_ALL_COLUMNS
                           WHERE COLUMN_SCHEMA = {s} AND COLUMN_TABLE = 'CLAIM_FEATURES_V'
                           ORDER BY COLUMN_ORDINAL_POSITION""", {"s": SCHEMA}).fetchcol()
    select = ",\n        ".join(
        "CASE WHEN PATIENT_AGE >= 90 THEN 90 ELSE FLOOR(PATIENT_AGE) END AS PATIENT_AGE_CAPPED"
        if c == "PATIENT_AGE" else f'"{c}"' for c in cols)
    conn.execute(f"CREATE OR REPLACE VIEW {SCHEMA}.V_CLAIM_FEATURES_SAFE AS SELECT\n        {select}\n"
                 f"    FROM {SCHEMA}.CLAIM_FEATURES_V\n"
                 f"    COMMENT IS 'Model features per claim, PHI-safe (patient_age capped at 90). "
                 f"Use for Ask Shield questions.'")

    if not conn.execute("SELECT COUNT(*) FROM EXA_DBA_USERS WHERE USER_NAME = {u}", {"u": USER}).fetchval():
        conn.execute(f'CREATE USER {USER} IDENTIFIED BY "{_password()}"')
        print(f"created user {USER} (password in {PW_FILE})")
    conn.execute(f"GRANT CREATE SESSION TO {USER}")
    # deployed-model manifest (versions, training metrics - no patient data) for "which model is live?" questions
    conn.execute(f"GRANT EXECUTE ON {SCHEMA}.MODEL_INFO TO {USER}")
    for obj in READABLE:
        conn.execute(f"GRANT SELECT ON {SCHEMA}.{obj} TO {USER}")
    if not quiet:
        granted = conn.execute("SELECT OBJECT_NAME FROM EXA_DBA_OBJ_PRIVS WHERE GRANTEE = {u} AND PRIVILEGE = 'SELECT' "
                               "ORDER BY 1", {"u": USER}).fetchcol()
        print(f"{USER} can SELECT: {', '.join(granted)}")
        leaked = sorted(set(granted) & set(NOT_READABLE))
        print("PHI tables granted:", leaked or "none")
    if own:
        conn.close()


if __name__ == "__main__":
    apply()

"""Small helpers shared by the Brick 5 deploy/test scripts."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pyexasol

ROOT = Path(__file__).resolve().parent.parent
PW_FILE = Path.home() / ".exasol-starter-kit/credentials/personal_sys_password"

# Argument lists for the UDFs, in signature order (also used by the Lua orchestration script)
DENIAL_RISK_ARGS = """claim_id, days_to_submit, days_left_to_filing_limit, is_filing_late, filing_limit_days,
    requires_prior_auth, has_prior_auth, is_pa_missing, is_dx_cpt_valid, is_invalid_icd,
    laterality_required, is_modifier_missing, is_laterality_conflict, is_em_level5,
    is_low_value_procedure, is_eligibility_gap, copay, deductible_remaining,
    coder_years_experience, coder_error_rate, log_amount, is_high_dollar, units, patient_age,
    provider_id, payer_id, payer_type, cpt_code, specialty, plan_type, place_of_service,
    coder_credential, auto_submit_threshold, block_threshold"""
PRIOR_AUTH_ARGS = "payer_id, payer_type, cpt_code, plan_type, place_of_service, specialty, amount, units, patient_age"
CODING_ARGS = ("cpt_code, icd10_code, modifier, service_date, specialty, coder_credential, "
               "coder_error_rate, coder_years_experience")


def connect(schema: str = "STARTER_KIT"):
    return pyexasol.connect(
        dsn=os.getenv("EXA_DSN", "127.0.0.1:8563"), user=os.getenv("EXA_USER", "sys"),
        password=os.getenv("EXA_PASSWORD") or PW_FILE.read_text().strip(),
        encryption=True, websocket_sslopt={"cert_reqs": 0}, schema=schema, compression=True,
    )


_SCRIPT_START = re.compile(r"^\s*CREATE\s+(OR\s+REPLACE\s+)?(\w+\s+)?(SCALAR\s+|SET\s+|ADAPTER\s+)?SCRIPT\b", re.I)


def split_sql(text: str) -> list[str]:
    """
    Split an Exasol SQL file into statements.
    CREATE ... SCRIPT bodies (Python / Lua) run until a line containing only '/', and are kept
    verbatim. Everything else is split on ';' at end of line, with full-line '--' comments dropped.
    """
    stmts, buf, in_script = [], [], False
    for line in text.splitlines():
        if in_script:
            if line.strip() == "/":
                stmts.append("\n".join(buf).strip())
                buf, in_script = [], False
            else:
                buf.append(line)
            continue
        if line.lstrip().startswith("--") or not line.strip():
            continue
        if not buf and _SCRIPT_START.match(line):
            in_script = True
            buf.append(line)
            continue
        buf.append(line)
        if line.rstrip().endswith(";"):
            stmts.append("\n".join(buf).rstrip().rstrip(";").strip())
            buf = []
    if buf:
        stmts.append("\n".join(buf).strip())
    return [s for s in stmts if s]

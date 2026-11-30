#!/usr/bin/env python3
"""
FirstPass — load REAL public denial benchmarks into Exasol.

Source: CMS Transparency in Coverage Public Use File (PY2026 release = plan-year 2024 claims), HealthCare.gov
individual-market medical plans (QHP). Public domain. Download (not stored in git):
    https://data.healthcare.gov/datafile/py2026/transparency_in_coverage_PUF.xlsx
    -> reference/benchmarks/transparency_in_coverage_PUF_py2026.xlsx

Tables (STARTER_KIT, readable by the app and Ask users; aggregate, no PHI):
  BENCHMARK_ISSUER_DENIALS   one row per insurer x state: in-network claims received / denied, denial rate,
                             internal appeals filed / overturned
  BENCHMARK_DENIAL_REASONS   denials by reason summed over all plans, mapped to FirstPass denial categories
Suppressed / not-applicable cells (*, **, ***, N/A) are skipped, never guessed.
CMS caveat: issuer-reported data; denial rates are not necessarily indicative of issuer quality.

    .venv/bin/python reference/load_benchmarks.py [path/to/transparency_in_coverage_PUF.xlsx]
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect  # noqa: E402

DEFAULT = ROOT / "reference/benchmarks/transparency_in_coverage_PUF_py2026.xlsx"
SHEET = "Transparency 2026 - Ind QHP"
DATA_YEAR, RELEASE = 2024, "PY2026"
REASONS = {   # PUF column -> (label, FirstPass category)
    "Plan_Number_Claims_Denied_Referral_Required": ("Referral / prior authorization required", "Prior auth"),
    "Plan_Number_Claims_Denied_Not_Medically_Necessary_Excluding_Behavioral_Health":
        ("Not medically necessary (excl. behavioral health)", "Medical necessity"),
    "Plan_Number_Claims_Denied_Not_Medically_Necessary_Behavioral_Health_Only":
        ("Not medically necessary (behavioral health)", "Medical necessity"),
    "Plan_Number_Claims_Denied_Due_To_Investigational_Experimental_Cosmetic_Proceduce":
        ("Investigational / experimental / cosmetic", "Medical necessity"),
    "Plan_Number_Claims_Denied_Due_To_Member_Not_Covered": ("Member not covered", "Eligibility"),
    "Plan_Number_Claims_Denied_Due_To_Administrative_Reason": ("Administrative reason", "Missing info / administrative"),
    "Plan_Number_Claims_Denied_Due_To_Out_Of_Network": ("Out of network", "Coverage / benefit"),
    "Plan_Number_Claims_Denied_Services_Excluded": ("Service excluded from plan", "Coverage / benefit"),
    "Plan_Number_Claims_Denied_Due_To_Enrolle_Benefit_Limit_Reached": ("Benefit limit reached", "Coverage / benefit"),
    "Plan_Number_Claims_Denied_Other": ("Other", "Other"),
}


def number(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None          # *, **, ***, N/A -> unknown, never imputed


def main():
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb[SHEET]
    rows = ws.iter_rows(min_row=3, values_only=True)
    header = [str(h).strip() if h else "" for h in next(rows)]
    ix = {h: i for i, h in enumerate(header)}
    issuers, reasons, plans = {}, {k: 0.0 for k in REASONS}, 0
    for r in rows:
        if not r or not r[ix["Issuer_ID"]]:
            continue
        plans += 1
        key = (str(r[ix["Issuer_ID"]]).strip(), str(r[ix["State"]]).strip())
        if key not in issuers:
            rec, den = number(r[ix["Issuer_Claims_Received_In_Network"]]), number(r[ix["Issuer_Claims_Denied_In_Network"]])
            issuers[key] = {
                "issuer_id": key[0], "state": key[1], "issuer_name": str(r[ix["Issuer_Name"]]).strip(),
                "claims_received_in": rec, "claims_denied_in": den,
                "denial_rate_in": (den / rec) if rec and den is not None and rec > 0 else None,
                "appeals_filed": number(r[ix["Issuer_Internal_Appeals_Filed"]]),
                "appeals_overturned": number(r[ix["Issuer_Number_Internal_Appeals_Overturned"]]),
            }
        for col in REASONS:
            v = number(r[ix[col]]) if col in ix else None
            if v:
                reasons[col] += v
    c = connect()
    c.execute("""CREATE TABLE IF NOT EXISTS STARTER_KIT.BENCHMARK_ISSUER_DENIALS (
        issuer_id VARCHAR(10) NOT NULL, state_code CHAR(2) NOT NULL, issuer_name VARCHAR(200) NOT NULL,
        claims_received_in DECIMAL(14,0), claims_denied_in DECIMAL(14,0), denial_rate_in DOUBLE,
        appeals_filed DECIMAL(12,0), appeals_overturned DECIMAL(12,0),
        data_year DECIMAL(4,0) NOT NULL, source_desc VARCHAR(200) NOT NULL, source_sha256 CHAR(64) NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS STARTER_KIT.BENCHMARK_DENIAL_REASONS (
        reason VARCHAR(100) NOT NULL, firstpass_category VARCHAR(40) NOT NULL, denials DECIMAL(14,0) NOT NULL,
        data_year DECIMAL(4,0) NOT NULL, source_desc VARCHAR(200) NOT NULL)""")
    src = f"CMS Transparency in Coverage PUF {RELEASE} (HealthCare.gov individual QHPs, {DATA_YEAR} claims)"
    c.execute("TRUNCATE TABLE STARTER_KIT.BENCHMARK_ISSUER_DENIALS")
    c.execute("TRUNCATE TABLE STARTER_KIT.BENCHMARK_DENIAL_REASONS")
    q = c.format.quote
    lit = lambda v: "NULL" if v is None else (repr(float(v)) if isinstance(v, float) else q(str(v)))  # noqa: E731
    vals = [f"({q(i['issuer_id'])}, {q(i['state'])}, {q(i['issuer_name'][:200])}, {lit(i['claims_received_in'])}, "
            f"{lit(i['claims_denied_in'])}, {lit(i['denial_rate_in'])}, {lit(i['appeals_filed'])}, "
            f"{lit(i['appeals_overturned'])}, {DATA_YEAR}, {q(src)}, {q(digest)})" for i in issuers.values()]
    for k in range(0, len(vals), 500):
        c.execute("INSERT INTO STARTER_KIT.BENCHMARK_ISSUER_DENIALS VALUES " + ",\n".join(vals[k:k + 500]))
    rvals = [f"({q(REASONS[col][0])}, {q(REASONS[col][1])}, {int(n)}, {DATA_YEAR}, {q(src)})"
             for col, n in reasons.items() if n > 0]
    if rvals:
        c.execute("INSERT INTO STARTER_KIT.BENCHMARK_DENIAL_REASONS VALUES " + ",\n".join(rvals))
    for reader in ("CLAIMS_SHIELD_APP", "CLAIMS_SHIELD_ASK"):
        for t in ("BENCHMARK_ISSUER_DENIALS", "BENCHMARK_DENIAL_REASONS"):
            c.execute(f"GRANT SELECT ON STARTER_KIT.{t} TO {reader}")
    known = [i for i in issuers.values() if i["denial_rate_in"] is not None]
    tot_r = sum(i["claims_received_in"] for i in known)
    tot_d = sum(i["claims_denied_in"] for i in known)
    print(f"{plans:,} plans -> {len(issuers):,} insurer x state rows ({len(known):,} with in-network denial data)")
    print(f"weighted in-network denial rate {tot_d / tot_r:.1%} over {tot_r:,.0f} claims")
    print("reasons:", {REASONS[k][0]: int(v) for k, v in sorted(reasons.items(), key=lambda kv: -kv[1]) if v})


if __name__ == "__main__":
    main()

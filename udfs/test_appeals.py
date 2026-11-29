#!/usr/bin/env python3
"""
Claims Shield — Screen 5 tests, run AS THE APP USER with no default schema (like Dash Server),
inside one transaction that is ROLLED BACK at the end.

Covers: PHI never reaches the prompt facts or the stored letter; save/submit/write-off rules;
least privilege. Does NOT call the Claude API (no key needed, no cost) - the template path
exercises the same save/submit flow.

    .venv/bin/python udfs/test_appeals.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pyexasol

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboards/claims_shield_app"))
import letters  # noqa: E402

APP = ROOT / "dashboards/claims_shield_app"
PW = (Path.home() / ".exasol-starter-kit/credentials/claims_shield_app_password").read_text().strip()
failures = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {detail}")
    if not ok:
        failures.append(name)


def main():
    c = pyexasol.connect(dsn="127.0.0.1:8563", user="claims_shield_app", password=PW, encryption=True,
                         websocket_sslopt={"cert_reqs": 0}, autocommit=False)

    def q(path, **p):
        st = c.execute((APP / path).read_text(), p)
        return [dict(zip(st.column_names(), r)) for r in st.fetchall()]

    def run(path, **p):
        return q(path, **p)[0]

    rows = q("queries/appeals/worklist.sql", status="NOT_STARTED", payer="")
    claim = rows[0]["CLAIM_ID"]
    other = rows[1]["CLAIM_ID"]
    ctx = q("queries/appeals/context.sql", claim_id=claim)[0]
    phi = q("queries/appeals/phi.sql", claim_id=claim)[0]

    print("Privacy")
    facts_json = json.dumps(letters.prompt_facts(ctx), default=str)
    leaked = [k for k in ("PATIENT_NAME", "DOB", "MEMBER_ID") if phi.get(k) and str(phi[k]) in facts_json]
    check("prompt facts contain no patient name / DOB / member ID", not leaked, f"leaked: {leaked}" if leaked else "")
    tpl = letters.draft_template(ctx)
    check("draft uses PHI placeholders", all(p in tpl["letter"] for p in letters.PLACEHOLDERS))
    filled = letters.fill_phi(tpl["letter"], phi)
    check("fill_phi substitutes locally", phi["PATIENT_NAME"] in filled and "[PATIENT NAME]" not in filled)

    print("Rules")
    r = run("actions/appeal_action.sql", claim_id=claim, action="SUBMIT_APPEAL", actor="test:bm", note="")
    check("submit without a letter is rejected", r["OUTCOME"] == "REJECTED", r["MSG"])
    r = run("actions/save_letter.sql", claim_id=claim, source="TEMPLATE", model="", text="too short",
            enclosures="", input_tokens=0, output_tokens=0, request_id="", actor="test:bm")
    check("too-short letter is rejected", r["OUTCOME"] == "REJECTED", r["MSG"])
    r = run("actions/save_letter.sql", claim_id=claim, source="TEMPLATE", model="", text=tpl["letter"],
            enclosures="\n".join(tpl["enclosures"]), input_tokens=0, output_tokens=0, request_id="", actor="test:bm")
    check("save letter v1", r["OUTCOME"] == "OK" and int(r["VERSION"]) == 1, r["MSG"])
    r = run("actions/save_letter.sql", claim_id=claim, source="TEMPLATE", model="", text=tpl["letter"],
            enclosures="", input_tokens=0, output_tokens=0, request_id="", actor="test:bm")
    check("save letter v2 (versioned)", r["OUTCOME"] == "OK" and int(r["VERSION"]) == 2, r["MSG"])
    stored = q("queries/appeals/letters.sql", claim_id=claim)[0]["LETTER_TEXT"]
    leaked = [k for k in ("PATIENT_NAME", "DOB", "MEMBER_ID") if phi.get(k) and str(phi[k]) in stored]
    check("stored letter contains placeholders, not PHI", not leaked and "[PATIENT NAME]" in stored)
    r = run("actions/appeal_action.sql", claim_id=claim, action="SUBMIT_APPEAL", actor="test:bm", note="")
    check("submit with a letter succeeds", r["OUTCOME"] == "OK", r["MSG"])
    st = c.execute("SELECT appeal_status FROM STARTER_KIT.denial_history WHERE claim_id = {c}", {"c": claim}).fetchval()
    check("denial moved to IN_PROGRESS", st == "IN_PROGRESS")
    r = run("actions/appeal_action.sql", claim_id=claim, action="WRITE_OFF", actor="test:bm", note="no longer needed")
    check("acting on an in-progress appeal is rejected", r["OUTCOME"] == "REJECTED", r["MSG"])
    r = run("actions/appeal_action.sql", claim_id=other, action="WRITE_OFF", actor="test:bm", note="")
    check("write-off without a reason is rejected", r["OUTCOME"] == "REJECTED", r["MSG"])
    r = run("actions/appeal_action.sql", claim_id=other, action="WRITE_OFF", actor="test:bm",
            note="Below small-balance threshold")
    check("write-off with a reason succeeds", r["OUTCOME"] == "OK", r["MSG"])
    r = run("actions/appeal_action.sql", claim_id=other, action="DELETE", actor="test:bm", note="")
    check("unknown action is rejected", r["OUTCOME"] == "REJECTED")
    n = c.execute("SELECT COUNT(*) FROM STARTER_KIT.claim_actions WHERE actor = 'test:bm'").fetchval()
    check("appeal actions audited", n == 2, f"({n} rows)")

    print("Least privilege")
    for label, sql in [("DELETE appeal_letters", "DELETE FROM STARTER_KIT.appeal_letters WHERE 1=0"),
                       ("UPDATE denial_history directly is allowed (needed by script) but DELETE is not",
                        "DELETE FROM STARTER_KIT.denial_history WHERE 1=0")]:
        try:
            c.execute(sql)
            check(f"{label} denied", False, "-> was ALLOWED")
        except pyexasol.ExaQueryError as e:
            check(f"{label} denied", "privilege" in str(e).lower())

    c.rollback()
    st = c.execute("SELECT appeal_status FROM STARTER_KIT.denial_history WHERE claim_id = {c}", {"c": claim}).fetchval()
    nl = c.execute("SELECT COUNT(*) FROM STARTER_KIT.appeal_letters").fetchval()
    check("rollback restored state", st == "NOT_STARTED" and nl == 0, f"(status {st}, letters {nl})")
    c.close()
    print("\nALL APPEALS TESTS PASSED" if not failures else f"\nFAILED: {failures}")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()

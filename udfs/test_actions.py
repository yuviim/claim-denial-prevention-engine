#!/usr/bin/env python3
"""
Claims Shield — Screen 2 write-path tests, run AS THE APP USER (claims_shield_app).

Everything runs in one transaction (autocommit off) and is ROLLED BACK at the end, so the
queue is left exactly as it was. Covers: every fix type re-scores the claim, every business
rule rejects what it should, bulk submit, and the least-privilege boundary.

    .venv/bin/python udfs/test_actions.py
"""
from __future__ import annotations

from pathlib import Path

import pyexasol

PW = (Path.home() / ".exasol-starter-kit/credentials/claims_shield_app_password").read_text().strip()
failures: list[str] = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {detail}")
    if not ok:
        failures.append(name)


def main():
    c = pyexasol.connect(dsn="127.0.0.1:8563", user="claims_shield_app", password=PW, encryption=True,
                         websocket_sslopt={"cert_reqs": 0}, autocommit=False)  # no schema, like Dash Server

    def act(claim, action, arg=None, note=None, actor="test:billing_manager"):
        r = c.execute("EXECUTE SCRIPT STARTER_KIT.shield_claim_action({c}, {a}, {g}, {u}, {n})",
                      {"c": claim, "a": action, "g": arg or "", "u": actor, "n": note or ""}).fetchone()
        return dict(zip(["claim", "outcome", "msg", "risk_before", "risk_after", "route_before", "route_after"], r))

    def pick(sql):
        return c.execute(sql).fetchone()

    snapshot = c.execute("SELECT COUNT(*), SUM(CASE WHEN status='PENDING' THEN 1 ELSE 0 END) FROM STARTER_KIT.claims").fetchone()

    # ---- fixes: each must change the field, re-score in-DB and lower risk ----
    print("Fixes (each re-scores the claim inside Exasol)")
    lat = pick("""SELECT q.claim_id, q.icd10_code FROM STARTER_KIT.v_presubmit_queue q
                  WHERE JSON_VALUE(q.coding_result, '$.reasons[0].rule') IN ('LATERALITY_CONFLICT','MODIFIER_MISSING')
                    AND q.icd10_code LIKE 'M17.1_' ORDER BY q.risk_score DESC LIMIT 1""")
    if lat:
        mod = "RT" if lat[1].endswith("1") else "LT"
        r = act(lat[0], "FIX_MODIFIER", mod)
        check("FIX_MODIFIER", r["outcome"] == "OK" and r["risk_after"] < r["risk_before"],
              f"{lat[0]} {r['risk_before']:.1f} {r['route_before']} -> {r['risk_after']:.1f} {r['route_after']}")
    icd = pick("""SELECT claim_id, icd10_code FROM STARTER_KIT.v_presubmit_queue
                  WHERE icd10_code IN ('M54.5','K21.0') ORDER BY risk_score DESC LIMIT 1""")
    if icd:
        new = {"M54.5": "M54.50", "K21.0": "K21.00"}[icd[1]]
        r = act(icd[0], "FIX_ICD", new)
        check("FIX_ICD (deleted code -> billable)", r["outcome"] == "OK" and r["risk_after"] < r["risk_before"],
              f"{icd[0]} {icd[1]}->{new}: {r['risk_before']:.1f} -> {r['risk_after']:.1f} {r['route_after']}")
    pa = pick("""SELECT f.claim_id FROM STARTER_KIT.claim_features_v f WHERE f.status='PENDING' AND f.is_pa_missing = 1
                 ORDER BY f.amount DESC LIMIT 1""")
    if pa:
        r = act(pa[0], "FIX_PA", "PA4471902233")
        check("FIX_PA", r["outcome"] == "OK" and r["risk_after"] < r["risk_before"],
              f"{pa[0]} {r['risk_before']:.1f} {r['route_before']} -> {r['risk_after']:.1f} {r['route_after']}")
    gap = pick("""SELECT f.claim_id FROM STARTER_KIT.claim_features_v f WHERE f.status='PENDING' AND f.is_eligibility_gap = 1
                  ORDER BY f.amount DESC LIMIT 1""")
    if gap:
        r = act(gap[0], "FIX_PAYER")
        check("FIX_PAYER (re-bill to active coverage)", r["outcome"] == "OK" and r["risk_after"] < r["risk_before"],
              f"{gap[0]}: {r['msg'][:40]} | {r['risk_before']:.1f} -> {r['risk_after']:.1f} {r['route_after']}")

    # ---- business rules ----
    print("Business rules")
    block = pick("SELECT claim_id FROM STARTER_KIT.v_presubmit_queue WHERE recommended_action='BLOCK' ORDER BY risk_score DESC LIMIT 1")[0]
    review = pick("SELECT claim_id FROM STARTER_KIT.v_presubmit_queue WHERE recommended_action='REVIEW' LIMIT 1")[0]
    clean = pick("SELECT claim_id FROM STARTER_KIT.v_presubmit_queue WHERE recommended_action='AUTO_SUBMIT' LIMIT 1")[0]
    check("SUBMIT a BLOCK claim is rejected", act(block, "SUBMIT")["outcome"] == "REJECTED")
    check("APPROVE_SUBMIT a BLOCK claim is rejected", act(block, "APPROVE_SUBMIT", note="looks fine")["outcome"] == "REJECTED")
    check("SUBMIT a REVIEW claim is rejected", act(review, "SUBMIT")["outcome"] == "REJECTED")
    check("APPROVE_SUBMIT without a note is rejected", act(review, "APPROVE_SUBMIT")["outcome"] == "REJECTED")
    r = act(review, "APPROVE_SUBMIT", note="Documentation reviewed, MDM supports level")
    check("APPROVE_SUBMIT with a note succeeds", r["outcome"] == "OK", r["msg"])
    check("acting on an already-submitted claim is rejected", act(review, "HOLD", note="too late")["outcome"] == "REJECTED")
    check("SUBMIT an AUTO_SUBMIT claim succeeds", act(clean, "SUBMIT")["outcome"] == "OK")
    check("HOLD without a note is rejected", act(block, "HOLD")["outcome"] == "REJECTED")
    check("HOLD with a note succeeds", act(block, "HOLD", note="Requesting op note from provider")["outcome"] == "OK")
    check("FIX_ICD with a deleted code is rejected", act(block, "FIX_ICD", "M54.5")["outcome"] == "REJECTED")
    check("FIX_MODIFIER with 'XX' is rejected", act(block, "FIX_MODIFIER", "XX")["outcome"] == "REJECTED")
    check("FIX_PA with SQL-ish input is rejected", act(block, "FIX_PA", "1'; DROP TABLE STARTER_KIT.claims--")["outcome"] == "REJECTED")
    check("unknown action is rejected", act(block, "DELETE")["outcome"] == "REJECTED")
    check("unknown claim is rejected", act("CLM99999999", "SUBMIT")["outcome"] == "REJECTED")
    n_log = c.execute("SELECT COUNT(*) FROM STARTER_KIT.claim_actions WHERE actor LIKE 'test:%'").fetchval()
    check("successful actions are audited", n_log >= 6, f"({n_log} audit rows)")

    # ---- bulk ----
    print("Bulk submit")
    expected = c.execute("""SELECT COUNT(*) FROM STARTER_KIT.claims c JOIN STARTER_KIT.claim_scores s ON s.claim_id = c.claim_id
                            WHERE c.status='PENDING' AND s.recommended_action='AUTO_SUBMIT' AND c.payer_id='NORTHBRIDGE'""").fetchval()
    n, amt = c.execute("EXECUTE SCRIPT STARTER_KIT.shield_bulk_submit('test:billing_manager', 'NORTHBRIDGE', NULL)").fetchone()
    left = c.execute("""SELECT COUNT(*) FROM STARTER_KIT.claims c JOIN STARTER_KIT.claim_scores s ON s.claim_id = c.claim_id
                        WHERE c.status='PENDING' AND s.recommended_action='AUTO_SUBMIT' AND c.payer_id='NORTHBRIDGE'""").fetchval()
    check("bulk submit (Northbridge Health clean claims)", int(n) == expected and left == 0, f"{int(n)} claims, ${amt:,.0f}")

    # ---- least privilege ----
    print("Least-privilege boundary (app user)")
    for label, sql in [("DELETE FROM STARTER_KIT.claims", "DELETE FROM STARTER_KIT.claims WHERE 1=0"),
                       ("UPDATE STARTER_KIT.coders", "UPDATE STARTER_KIT.coders SET error_rate = 0 WHERE 1=0"),
                       # (payer_rules is writable since Screen 8 - only via audited scripts; see test_rules.py)
                       ("DROP TABLE", "DROP TABLE STARTER_KIT.claim_actions"),
                       ("EXECUTE shield_demo_reset", "EXECUTE SCRIPT STARTER_KIT.shield_demo_reset()")]:
        try:
            c.execute(sql)
            check(f"{label} is denied", False, "-> was ALLOWED")
        except pyexasol.ExaQueryError as e:
            check(f"{label} is denied", "privilege" in str(e).lower(), "")

    c.rollback()
    after = c.execute("SELECT COUNT(*), SUM(CASE WHEN status='PENDING' THEN 1 ELSE 0 END) FROM STARTER_KIT.claims").fetchone()
    leftover = c.execute("SELECT COUNT(*) FROM STARTER_KIT.claim_actions WHERE actor LIKE 'test:%'").fetchval()
    check("rollback restored the queue", tuple(after) == tuple(snapshot) and leftover == 0,
          f"(pending {after[1]}, test audit rows {leftover})")
    c.close()
    print("\nALL ACTION TESTS PASSED" if not failures else f"\nFAILED: {failures}")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()

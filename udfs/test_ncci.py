#!/usr/bin/env python3
"""
FirstPass — NCCI PTP guardrail test (needs reference/load_ncci.py to have loaded at least part f1).
Inserts three synthetic visits (temporary PENDING claims), scores them, checks the outcome, removes them.

    .venv/bin/python udfs/test_ncci.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from shield_db import connect  # noqa: E402

c = connect()
ok = True


def find_pair(indicator, col2="99214"):
    return c.execute("""SELECT column1_code FROM STARTER_KIT.NCCI_PTP_EDITS WHERE modifier_indicator = {i}
                        AND column2_code = {c2} AND deletion_date IS NULL ORDER BY column1_code LIMIT 1""",
                     {"i": indicator, "c2": col2}).fetchval()


try:
    one, zero = find_pair("1"), find_pair("0")
    if not (one and zero):
        raise SystemExit("NCCI edits not loaded: run reference/load_ncci.py")
    base = c.execute("""SELECT patient_id, payer_id, provider_id, coder_id, icd10_code, place_of_service
                        FROM STARTER_KIT.CLAIMS WHERE status = 'PENDING' AND cpt_code = '99214' LIMIT 1""").fetchone()
    cases = [("NCCIT0000001", one, None, 3), ("NCCIT0000002", "99214", None, 3),
             ("NCCIT0000003", one, None, 5), ("NCCIT0000004", "99214", "25", 5),
             ("NCCIT0000005", zero, None, 7), ("NCCIT0000006", "99214", None, 7)]
    for cid, cpt, mod, d in cases:
        c.execute(f"""INSERT INTO STARTER_KIT.CLAIMS (claim_id, patient_id, payer_id, provider_id, coder_id, cpt_code,
                      modifier, icd10_code, units, place_of_service, amount, service_date, status)
                      VALUES ({{a}}, {{p}}, {{y}}, {{v}}, {{co}}, {{cpt}}, {{m}}, {{icd}}, 1, {{pos}}, 180,
                              CURRENT_DATE - {d}, 'PENDING')""",
                  {"a": cid, "p": base[0], "y": base[1], "v": base[2], "co": base[3], "cpt": cpt, "m": mod,
                   "icd": base[4], "pos": base[5]})
    c.execute("EXECUTE SCRIPT STARTER_KIT.SHIELD_SCORE_CLAIMS('PENDING')")
    r = {row[0]: row[1:] for row in c.execute("""SELECT claim_id, recommended_action, ncci_edit FROM STARTER_KIT.CLAIM_SCORES
                                                WHERE claim_id LIKE 'NCCIT%'""")}
    checks = [
        ("modifier-allowed pair, no modifier -> flagged, not auto-submitted",
         r["NCCIT0000002"][1] is not None and one in r["NCCIT0000002"][1] and r["NCCIT0000002"][0] != "AUTO_SUBMIT"),
        ("modifier-allowed pair with modifier 25 -> not flagged", r["NCCIT0000004"][1] is None),
        ("never-together pair -> BLOCK", r["NCCIT0000006"][0] == "BLOCK" and r["NCCIT0000006"][1] is not None),
        ("column-1 lines are never flagged", all(r[k][1] is None for k in ("NCCIT0000001", "NCCIT0000003", "NCCIT0000005"))),
    ]
    for name, cond in checks:
        ok &= bool(cond)
        print(f"  {'PASS' if cond else 'FAIL'} {name}")
finally:
    c.execute("DELETE FROM STARTER_KIT.CLAIM_SCORES WHERE claim_id LIKE 'NCCIT%'")
    c.execute("DELETE FROM STARTER_KIT.CLAIMS WHERE claim_id LIKE 'NCCIT%'")
print("all passed (test claims removed)" if ok else "FAILED")
sys.exit(0 if ok else 1)

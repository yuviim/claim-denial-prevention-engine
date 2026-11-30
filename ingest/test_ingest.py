#!/usr/bin/env python3
"""
FirstPass — end-to-end tests for file import through the import service (127.0.0.1:4911), using the synthetic
sample files (ingest/make_samples.py). Everything the tests load is removed again at the end.

    .venv/bin/python ingest/test_ingest.py
"""
from __future__ import annotations

import base64
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect  # noqa: E402

CRED = Path.home() / ".exasol-starter-kit/credentials"
H = {"X-FirstPass-Token": (CRED / "integration_service_token").read_text().strip()}
URL = "http://127.0.0.1:4911"
SAMPLES = Path(tempfile.mkdtemp(prefix="firstpass-import-test-"))
passed = failed = 0
batches = []


def check(name, cond, detail=""):
    global passed, failed
    passed, failed = (passed + 1, failed) if cond else (passed, failed + 1)
    print(f"  {'PASS' if cond else 'FAIL'} {name} {'' if cond else detail}")


def post(path, body):
    r = httpx.post(URL + path, json=body, headers=H, timeout=300)
    return r.status_code, r.json()


def preview_bytes(name, data, **kw):
    return post("/import/preview", dict({"filename": name, "content_b64": base64.b64encode(data).decode()}, **kw))


def preview_file(name, **kw):
    return preview_bytes(name, (SAMPLES / name).read_bytes(), **kw)


def cleanup(db, where_batches):
    for b in where_batches:
        sub = "(SELECT claim_id FROM STARTER_KIT.IMPORT_CLAIM_MAP WHERE batch_id = {b})"
        for t in ("DENIAL_HISTORY", "CLAIM_SCORES", "CLAIMS"):
            db.execute(f"DELETE FROM STARTER_KIT.{t} WHERE claim_id IN {sub}", {"b": b})
        for t in ("IMPORT_CLAIM_MAP", "REMIT_ADJUSTMENTS", "IMPORT_BATCHES"):
            db.execute(f"DELETE FROM STARTER_KIT.{t} WHERE batch_id = {{b}}", {"b": b})


def main():
    db = connect()
    # a fresh, uniquely numbered synthetic sample set per run: independent of anything already loaded
    subprocess.run([sys.executable, str(ROOT / "ingest/make_samples.py"), "--out", str(SAMPLES),
                    "--prefix", f"T{int(time.time()) % 100000:05d}", "--seed", str(int(time.time()) % 1000)],
                   check=True, capture_output=True)
    # leftovers from an interrupted earlier run (loaded_by = test) or orphaned map rows
    cleanup(db, db.execute("SELECT batch_id FROM STARTER_KIT.IMPORT_BATCHES WHERE loaded_by = 'test'").fetchcol()
            + db.execute("SELECT DISTINCT batch_id FROM STARTER_KIT.IMPORT_CLAIM_MAP WHERE batch_id NOT IN "
                         "(SELECT batch_id FROM STARTER_KIT.IMPORT_BATCHES)").fetchcol())
    print("837P claims")
    code, p = preview_file("claims_837p.x12")
    check("837P preview OK", code == 200 and p["kind"] == "837P", p)
    st = p.get("stats", {})
    print("     stats:", st, "| errors:", len(p.get("errors", [])), "| warnings:", len(p.get("warnings", [])))
    check("all lines valid (patients, payers, providers resolve)", st.get("valid") == st.get("lines") and st["lines"] > 0,
          p.get("errors", [])[:3])
    check("no names/DOB in preview sample", not any(k in str(p["sample"]).upper() for k in ("JANE", "DOE", "1970")))
    code, l = post("/import/load", {"token": p["token"], "mode": "PENDING", "actor": "test"})
    check("837P load", code == 200 and l["inserted"] == st["valid"], l)
    batches.append(l.get("batch_id"))
    n = db.execute("SELECT COUNT(*) FROM STARTER_KIT.CLAIMS c JOIN STARTER_KIT.IMPORT_CLAIM_MAP m ON m.claim_id = c.claim_id "
                   "WHERE m.batch_id = {b} AND c.status = 'PENDING'", {"b": l.get("batch_id")}).fetchval()
    check("claims landed as PENDING", n == st["valid"], n)
    code, again = post("/import/load", {"token": p["token"], "mode": "PENDING", "actor": "test"})
    check("same preview token cannot load twice", code == 400, again)
    code, p2 = preview_file("claims_837p.x12")
    check("same file again: flagged as already loaded", p2.get("already_loaded") == l.get("batch_id"), p2.get("already_loaded"))
    check("same file again: claims counted as already imported, none valid", p2["stats"]["valid"] == 0
          and p2["stats"]["already_imported"] == st["lines"], p2["stats"])

    print("835 remittances")
    code, r = preview_file("remits_835.x12")
    check("835 preview OK", code == 200 and r["kind"] == "835", r)
    rs = r.get("stats", {})
    print("     stats:", rs)
    check("every remit line matched to an imported claim", rs.get("lines_matched") == st["lines"] and rs["invalid"] == 0,
          r.get("errors", [])[:3])
    code, lr = post("/import/load", {"token": r["token"], "actor": "test"})
    check("835 load", code == 200 and lr["updated"] == rs["lines_matched"], lr)
    batches.append(lr.get("batch_id"))
    rows = db.execute("""SELECT c.status, COUNT(*), SUM(c.paid_amount) FROM STARTER_KIT.CLAIMS c
                         JOIN STARTER_KIT.IMPORT_CLAIM_MAP m ON m.claim_id = c.claim_id
                         WHERE m.batch_id = {b} GROUP BY c.status""", {"b": batches[0]}).fetchall()
    print("     claim status after 835:", rows)
    check("claims now PAID / DENIED", {r[0] for r in rows} <= {"PAID", "DENIED"} and len(rows) >= 1, rows)
    d = db.execute("""SELECT COUNT(*), MIN(carc_code), MIN(appeal_status), MIN(DAYS_BETWEEN(appeal_deadline, denial_date))
                      FROM STARTER_KIT.DENIAL_HISTORY h JOIN STARTER_KIT.IMPORT_CLAIM_MAP m ON m.claim_id = h.claim_id
                      WHERE m.batch_id = {b}""", {"b": batches[0]}).fetchone()
    check("denials recorded with CARC, NOT_STARTED, payer appeal window", int(d[0]) == lr["denials"] and d[1]
          and d[2] == "NOT_STARTED" and int(d[3]) > 0, d)
    a = db.execute("SELECT COUNT(*), COUNT(DISTINCT group_code) FROM STARTER_KIT.REMIT_ADJUSTMENTS WHERE batch_id = {b}",
                   {"b": lr.get("batch_id")}).fetchone()
    check("all adjustments stored (CO/PR groups)", int(a[0]) > 0 and int(a[1]) >= 2, a)

    print("CSV extract")
    code, c = preview_file("claims.csv")
    check("CSV auto-detected as claims, all columns auto-mapped", code == 200 and c["kind"] == "CSV_CLAIMS"
          and not c.get("needs_mapping"), c.get("csv"))
    check("CSV rows valid", c["stats"]["valid"] == c["stats"]["rows"], c.get("errors", [])[:3])
    code, lc = post("/import/load", {"token": c["token"], "mode": "SUBMITTED", "actor": "test"})
    check("CSV load as SUBMITTED", code == 200 and lc["inserted"] == c["stats"]["valid"], lc)
    batches.append(lc.get("batch_id"))
    bad_csv = b"Claim #,Member,Something\nX1,UHC1,foo\n"
    code, m = preview_bytes("odd.csv", bad_csv, target="claims")
    check("CSV with unknown columns asks for mapping", m.get("needs_mapping") and "cpt" in m["csv"]["missing"], m)

    print("bad input")
    code, e = preview_bytes("junk.x12", b"hello world, not an edi file")
    check("non-X12, non-CSV file rejected", code == 400, e)
    code, e = preview_bytes("bad.x12", (SAMPLES / "claims_837p.x12").read_bytes().replace(b"CLM*", b"CLM*B").replace(b"SV1*HC:", b"SV1*HC:9", 2))
    check("bad CPT codes reported per line, rest still valid", code == 200 and e["stats"]["invalid"] >= 1
          and any("CPT" in x["message"] for x in e["errors"]), e.get("errors", [])[:2])
    trunc = (SAMPLES / "remits_835.x12").read_bytes().split(b"IEA*")[0]
    code, e = preview_bytes("trunc.x12", trunc)
    check("truncated file -> warning about missing IEA", any("IEA" in w["message"] for w in e.get("warnings", [])), e)
    inj = (SAMPLES / "claims_837p.x12").read_bytes().replace(b"CLM*", b"CLM*X');DROP TABLE CLAIMS;--", 1)
    code, e = preview_bytes("inject.x12", inj)
    if code == 200 and e.get("loadable"):
        code2, l2 = post("/import/load", {"token": e["token"], "mode": "PENDING", "actor": "test"})
        batches.append(l2.get("batch_id"))
    still = db.execute("SELECT COUNT(*) FROM STARTER_KIT.CLAIMS").fetchval()
    check("SQL-injection attempt in claim number is just data", still > 50000, still)
    code, e = post("/import/preview", {"filename": "x", "content_b64": "%%%"})
    check("invalid base64 rejected", code == 400, e)
    r = httpx.post(URL + "/import/preview", json={}, timeout=10)
    check("no token -> 401", r.status_code == 401)

    # ---- cleanup: remove everything these tests loaded
    cleanup(db, [b for b in batches if b])
    print(f"\n{passed} passed, {failed} failed (test data removed)")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

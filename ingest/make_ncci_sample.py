#!/usr/bin/env python3
"""
FirstPass — generate a SYNTHETIC 837P that demonstrates the CMS NCCI PTP guardrail.

Code pairs are picked at run time from STARTER_KIT.NCCI_PTP_EDITS (load them first: reference/load_ncci.py), so the
output contains NCCI-derived pairings and is written to the git-ignored reference/ncci/ folder by default.
Patients, payers and providers come from the synthetic demo data so everything resolves on import.

Claims in the file (each claim = one visit: same patient, provider and date of service):
  1  "never together" pair (modifier indicator 0), no modifier       -> column-2 line BLOCK
  2  "modifier allowed" pair (indicator 1), no modifier              -> column-2 line REVIEW (not auto-submitted)
  3  the same indicator-1 pair, column-2 line carries modifier 59    -> passes the NCCI check
  4  a single clean line (control)                                   -> no NCCI finding

    .venv/bin/python ingest/make_ncci_sample.py [--out reference/ncci/ncci_test_837p.x12]
"""
from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "udfs"))
sys.path.insert(0, str(HERE))
from make_samples import C, T, isa, seg  # noqa: E402
from shield_db import connect  # noqa: E402

PAIR_SQL = """
SELECT e.column1_code, e.column2_code, e.rationale
FROM STARTER_KIT.NCCI_PTP_EDITS e
LEFT JOIN STARTER_KIT.CODE_REFERENCE r1 ON r1.code = e.column1_code AND r1.code_system = 'CPT'
LEFT JOIN STARTER_KIT.CODE_REFERENCE r2 ON r2.code = e.column2_code AND r2.code_system = 'CPT'
WHERE e.modifier_indicator = {mi} AND e.deletion_date IS NULL AND e.effective_date <= CURRENT_DATE - 30
  AND e.column1_code <> e.column2_code AND e.column1_code NOT LIKE '%T' AND e.column2_code NOT LIKE '%T'
ORDER BY (CASE WHEN r1.code IS NOT NULL THEN 1 ELSE 0 END) + (CASE WHEN r2.code IS NOT NULL THEN 1 ELSE 0 END) DESC,
         e.column1_code, e.column2_code
LIMIT 1"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "reference/ncci/ncci_test_837p.x12"))
    out = Path(ap.parse_args().out)
    c = connect()
    p0 = c.execute(PAIR_SQL, {"mi": "0"}).fetchone()
    p1 = c.execute(PAIR_SQL, {"mi": "1"}).fetchone()
    if not (p0 and p1):
        raise SystemExit("NCCI edits not loaded: run reference/load_ncci.py first")
    known = {r[0] for r in c.execute("SELECT code FROM STARTER_KIT.CODE_REFERENCE WHERE code_system = 'CPT'")}

    def icd_for(cpt, fallback):
        v = c.execute("""SELECT MIN(icd10_code) FROM STARTER_KIT.CPT_ICD_CROSSWALK
                         WHERE cpt_code = {c} AND is_valid""", {"c": cpt}).fetchval()
        return v or fallback

    def template(cpt):
        """A real demo visit for this procedure: member with active coverage, the provider (NPI) who performs it,
        its usual place of service and diagnosis - so the test claim looks like a real one of its kind."""
        return c.execute("""
            SELECT e.member_id, c.payer_id, p.name, pv.npi, c.icd10_code, c.place_of_service
            FROM STARTER_KIT.CLAIMS c
            JOIN STARTER_KIT.ELIGIBILITY e ON e.patient_id = c.patient_id AND e.payer_id = c.payer_id
                 AND CURRENT_DATE BETWEEN e.effective_date AND COALESCE(e.term_date, DATE '9999-12-31')
            JOIN STARTER_KIT.PAYERS p ON p.payer_id = c.payer_id
            JOIN STARTER_KIT.PROVIDERS pv ON pv.provider_id = c.provider_id
            WHERE c.claim_id LIKE 'CLM0%' AND c.cpt_code = {c}
            ORDER BY c.claim_id LIMIT 1""", {"c": cpt}).fetchone()

    def charge(cpt, default):
        v = c.execute("""SELECT MEDIAN(amount) FROM STARTER_KIT.CLAIMS
                         WHERE claim_id LIKE 'CLM0%' AND cpt_code = {c}""", {"c": cpt}).fetchval()
        return round(float(v), 2) if v else default

    def anchor(pair):        # the visit is modelled on whichever code of the pair the demo data knows
        return template(pair[0]) or template(pair[1]) or template("99213")

    bases = [anchor(p0), anchor(p1), anchor(p1), template("99213")]
    if not all(bases):
        raise SystemExit("no synthetic members with active coverage")
    today = date.today()
    stamp = datetime.now().strftime("%y%m%d%H%M")

    def line(cpt, mod, icd, charge):
        return {"cpt": cpt, "mod": mod, "icd": icd, "charge": charge}

    scen = [
        ("never together, no modifier", [line(p0[0], None, icd_for(p0[0], bases[0][4]), charge(p0[0], 420.0)),
                                         line(p0[1], None, icd_for(p0[1], bases[0][4]), charge(p0[1], 160.0))]),
        ("modifier allowed, no modifier", [line(p1[0], None, icd_for(p1[0], bases[1][4]), charge(p1[0], 380.0)),
                                           line(p1[1], None, icd_for(p1[1], bases[1][4]), charge(p1[1], 140.0))]),
        ("modifier allowed, modifier 59", [line(p1[0], None, icd_for(p1[0], bases[2][4]), charge(p1[0], 380.0)),
                                           line(p1[1], "59", icd_for(p1[1], bases[2][4]), charge(p1[1], 140.0))]),
        ("control, single line", [line("99213", None, icd_for("99213", bases[3][4]), charge("99213", 130.0))]),
    ]
    body = [seg("ST", "837", "0001", "005010X222A1"),
            seg("BHT", "0019", "00", "FPNCCI", f"{today:%Y%m%d}", "1200", "CH"),
            seg("NM1", "41", "2", "FIRSTPASS DEMO CLINIC", "", "", "", "", "46", "FP12345"),
            seg("NM1", "40", "2", "DEMO CLEARINGHOUSE", "", "", "", "", "46", "CH99999"),
            seg("HL", 1, "", "20", "1"),
            seg("NM1", "85", "2", "FIRSTPASS DEMO CLINIC", "", "", "", "", "XX", "1999999984")]
    refs = []
    for i, ((label, lines), b) in enumerate(zip(scen, bases), 1):
        member, payer, payer_name, npi, _, pos = b
        ref = f"NCCI{stamp}{i:02d}"
        refs.append((ref, label, lines))
        svc = today - timedelta(days=5 + i)
        dx = []
        for ln in lines:
            if ln["icd"] not in dx:
                dx.append(ln["icd"])
        body += [seg("HL", i + 1, "1", "22", "0"), seg("SBR", "P", "18", "", "", "", "", "", "", "CI"),
                 seg("NM1", "IL", "1", "DOE", "JANE", "", "", "", "MI", member),       # synthetic name, never stored
                 seg("DMG", "D8", "19700101", "F"),
                 seg("NM1", "PR", "2", payer_name.upper(), "", "", "", "", "PI", payer),
                 seg("CLM", ref, f"{sum(x['charge'] for x in lines):.2f}", "", "", f"{pos}{C}B{C}1", "Y", "A", "Y", "Y"),
                 seg("DTP", "431", "D8", f"{svc:%Y%m%d}"),
                 seg("HI", *[f"{'ABK' if j == 0 else 'ABF'}{C}{d.replace('.', '')}" for j, d in enumerate(dx)]),
                 seg("NM1", "82", "1", "PROVIDER", "DEMO", "", "", "", "XX", npi)]
        for j, ln in enumerate(lines, 1):
            proc = f"HC{C}{ln['cpt']}" + (f"{C}{ln['mod']}" if ln["mod"] else "")
            body += [seg("LX", j), seg("SV1", proc, f"{ln['charge']:.2f}", "UN", 1, "", "", str(dx.index(ln["icd"]) + 1)),
                     seg("DTP", "472", "D8", f"{svc:%Y%m%d}"), seg("REF", "6R", f"{ref}-{j}")]
    body.append(seg("SE", len(body) + 1, "0001"))
    x = (isa(7, today) + T + seg("GS", "HC", "FIRSTPASSDEMO", "CLEARINGHOUSE", f"{today:%Y%m%d}", "1200", "7", "X",
                                  "005010X222A1") + "".join(body) + seg("GE", "1", "7") + seg("IEA", "1", "000000007"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(x.replace(T, T + "\n"))
    print(f"wrote {out}")
    print(f"never-together pair : {p0[0]} + {p0[1]}  ({p0[2]})")
    print(f"modifier-allowed    : {p1[0]} + {p1[1]}  ({p1[2]})")
    for ref, label, lines in refs:
        codes = " + ".join(ln["cpt"] + (f"-{ln['mod']}" if ln["mod"] else "") for ln in lines)
        flag = "" if all(ln["cpt"] in known for ln in lines) else "  (code not in FirstPass code list: scored with fewer features)"
        print(f"  {ref}  {label:32s} {codes}{flag}")


if __name__ == "__main__":
    main()

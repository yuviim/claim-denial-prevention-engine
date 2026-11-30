#!/usr/bin/env python3
"""
FirstPass — generate SYNTHETIC sample files for the Import data tab, built from the synthetic demo data so every
patient (member ID), payer and provider resolves:

  ingest/samples/claims_837p.x12     837P with N claims (multi-line claims included), new claim numbers
  ingest/samples/remits_835.x12      835 for the same claims: paid, partially paid and denied (CARC/RARC)
  ingest/samples/claims.csv          the same kind of claims as a billing-system CSV extract

    .venv/bin/python ingest/make_samples.py [--claims 40] [--seed 11]
"""
from __future__ import annotations

import argparse
import csv
import random
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect  # noqa: E402

OUT = Path(__file__).resolve().parent / "samples"
E, C, T = "*", ":", "~"


def isa(ctrl, today):
    return (f"ISA*00*          *00*          *ZZ*FIRSTPASSDEMO  *ZZ*CLEARINGHOUSE  *{today:%y%m%d}*1200*^*00501*"
            f"{ctrl:09d}*0*T*:")


def seg(*els):
    return E.join(str(x) for x in els) + T


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--claims", type=int, default=40)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--prefix", default="PCN", help="claim number prefix (tests use their own)")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()
    out = Path(args.out)
    rng = random.Random(args.seed)
    c = connect()
    # templates: real combinations from the demo data (member id <-> payer, provider NPI, CPT/ICD pairs)
    rows = c.execute("""
        SELECT e.member_id, c.payer_id, p.name, pv.npi, c.cpt_code, c.modifier, c.icd10_code, c.units,
               c.place_of_service, c.amount, c.prior_auth_number
        FROM STARTER_KIT.CLAIMS c
        JOIN STARTER_KIT.ELIGIBILITY e ON e.patient_id = c.patient_id AND e.payer_id = c.payer_id
             AND c.service_date BETWEEN e.effective_date AND COALESCE(e.term_date, DATE '9999-12-31')
        JOIN STARTER_KIT.PAYERS p ON p.payer_id = c.payer_id
        JOIN STARTER_KIT.PROVIDERS pv ON pv.provider_id = c.provider_id
        WHERE c.status = 'PAID' AND c.claim_id LIKE 'CLM0%'
        ORDER BY RANDOM() LIMIT 400""").fetchall()
    today = date.today()
    claims = []
    for i in range(args.claims):
        base = rng.choice(rows)
        member, payer, payer_name, npi = base[0], base[1], base[2], base[3]
        n_lines = rng.choice([1, 1, 1, 2, 3])
        lines = []
        for k in range(n_lines):
            r = base if k == 0 else rng.choice([x for x in rows if x[1] == payer] or [base])
            lines.append({"cpt": r[4], "mod": r[5], "icd": r[6], "units": int(r[7]), "pos": r[8],
                          "charge": float(r[9]), "pa": r[10]})
        svc = today - timedelta(days=rng.randint(3, 25))
        claims.append({"ref": f"{args.prefix}{today:%y%m%d}{i + 1:04d}", "member": member, "payer": payer,
                       "payer_name": payer_name.upper(), "npi": npi, "svc": svc, "lines": lines,
                       "pa": lines[0]["pa"]})

    out.mkdir(parents=True, exist_ok=True)
    # ---------------- 837P ----------------
    body = [seg("ST", "837", "0001", "005010X222A1"),
            seg("BHT", "0019", "00", "FP0001", f"{today:%Y%m%d}", "1200", "CH"),
            seg("NM1", "41", "2", "FIRSTPASS DEMO CLINIC", "", "", "", "", "46", "FP12345"),
            seg("NM1", "40", "2", "DEMO CLEARINGHOUSE", "", "", "", "", "46", "CH99999")]
    hl = 1
    body += [seg("HL", hl, "", "20", "1"), seg("NM1", "85", "2", "FIRSTPASS DEMO CLINIC", "", "", "", "", "XX",
                                                "1999999984")]
    for cl in claims:
        hl += 1
        body += [seg("HL", hl, "1", "22", "0"), seg("SBR", "P", "18", "", "", "", "", "", "", "CI"),
                 seg("NM1", "IL", "1", "DOE", "JANE", "", "", "", "MI", cl["member"]),   # synthetic name, never stored
                 seg("DMG", "D8", "19700101", "F"),
                 seg("NM1", "PR", "2", cl["payer_name"], "", "", "", "", "PI", cl["payer"])]
        total = sum(x["charge"] for x in cl["lines"])
        body.append(seg("CLM", cl["ref"], f"{total:.2f}", "", "", f"{cl['lines'][0]['pos']}{C}B{C}1", "Y", "A", "Y", "Y"))
        body.append(seg("DTP", "431", "D8", f"{cl['svc']:%Y%m%d}"))
        if cl["pa"]:
            body.append(seg("REF", "G1", cl["pa"]))
        dx = []
        for ln in cl["lines"]:
            if ln["icd"] not in dx:
                dx.append(ln["icd"])
        body.append(seg("HI", *[f"{'ABK' if j == 0 else 'ABF'}{C}{d.replace('.', '')}" for j, d in enumerate(dx)]))
        body.append(seg("NM1", "82", "1", "PROVIDER", "DEMO", "", "", "", "XX", cl["npi"]))
        for j, ln in enumerate(cl["lines"], 1):
            proc = f"HC{C}{ln['cpt']}" + (f"{C}{ln['mod']}" if ln["mod"] else "")
            body += [seg("LX", j), seg("SV1", proc, f"{ln['charge']:.2f}", "UN", ln["units"], "", "",
                                       str(dx.index(ln["icd"]) + 1)),
                     seg("DTP", "472", "D8", f"{cl['svc']:%Y%m%d}"), seg("REF", "6R", f"{cl['ref']}-{j}")]
    body.append(seg("SE", len(body) + 1, "0001"))
    x837 = (isa(1, today) + T + seg("GS", "HC", "FIRSTPASSDEMO", "CLEARINGHOUSE", f"{today:%Y%m%d}", "1200", "1", "X",
                                     "005010X222A1") + "".join(body) + "\n" + seg("GE", "1", "1") + seg("IEA", "1", "000000001"))
    (out / "claims_837p.x12").write_text(x837.replace(T, T + "\n"))

    # ---------------- 835 (all claims of one payer per file is typical; demo: one file, payer of claim 1) ----------
    pay_date = today
    remits, total_paid = [], 0.0
    denial_codes = [("CO", "197", "N54"), ("CO", "16", "M51"), ("CO", "50", "N115"), ("CO", "29", None),
                    ("CO", "11", "M76"), ("CO", "4", "M20")]
    for cl in claims:
        outcome = rng.random()
        clp_lines, paid_total = [], 0.0
        for ln in cl["lines"]:
            if outcome < 0.25:                       # denied
                grp, carc, rarc = rng.choice(denial_codes)
                paid, adj = 0.0, [(grp, carc, ln["charge"])]
            else:
                allowed = round(ln["charge"] * rng.uniform(0.55, 0.85), 2)
                pr = round(allowed * rng.choice([0, 0, 0.2]), 2)
                paid = round(allowed - pr, 2)
                adj = [("CO", "45", round(ln["charge"] - allowed, 2))] + ([("PR", "2", pr)] if pr else [])
                rarc = None
            paid_total += paid
            clp_lines.append((ln, paid, adj, rarc))
        status = "4" if all(p == 0 for _, p, _, _ in clp_lines) else "1"
        remits.append((cl, status, round(paid_total, 2), clp_lines))
        total_paid += paid_total
    body = [seg("ST", "835", "0001"),
            seg("BPR", "I", f"{total_paid:.2f}", "C", "ACH", "CCP", "01", "999999999", "DA", "123456", "1512345678",
                "", "01", "999988880", "DA", "98765", f"{pay_date:%Y%m%d}"),
            seg("TRN", "1", f"EFT{today:%y%m%d}01", "1512345678"),
            seg("DTM", "405", f"{pay_date:%Y%m%d}"),
            seg("N1", "PR", "DEMO PAYER REMITTANCE CENTER"),
            seg("N1", "PE", "FIRSTPASS DEMO CLINIC", "XX", "1999999984"),
            seg("LX", "1")]
    for cl, status, paid_total, clp_lines in remits:
        charge = sum(ln["charge"] for ln, *_ in clp_lines)
        pr_total = sum(a[2] for _, _, adj, _ in clp_lines for a in adj if a[0] == "PR")
        body.append(seg("CLP", cl["ref"], status, f"{charge:.2f}", f"{paid_total:.2f}", f"{pr_total:.2f}", "12",
                        f"PAYERCTRL{cl['ref'][-4:]}"))
        body.append(seg("NM1", "QC", "1", "DOE", "JANE", "", "", "", "MI", cl["member"]))
        body.append(seg("DTM", "232", f"{cl['svc']:%Y%m%d}"))
        for j, (ln, paid, adj, rarc) in enumerate(clp_lines, 1):
            proc = f"HC{C}{ln['cpt']}" + (f"{C}{ln['mod']}" if ln["mod"] else "")
            body.append(seg("SVC", proc, f"{ln['charge']:.2f}", f"{paid:.2f}", "", ln["units"]))
            body.append(seg("DTM", "472", f"{cl['svc']:%Y%m%d}"))
            for grp in sorted({a[0] for a in adj}):
                trip = [x for a in adj if a[0] == grp for x in (a[1], f"{a[2]:.2f}", "")]
                body.append(seg("CAS", grp, *trip))
            body.append(seg("REF", "6R", f"{cl['ref']}-{j}"))
            if rarc:
                body.append(seg("LQ", "HE", rarc))
    body.append(seg("SE", len(body) + 1, "0001"))
    x835 = (isa(2, today) + T + seg("GS", "HP", "CLEARINGHOUSE", "FIRSTPASSDEMO", f"{today:%Y%m%d}", "1200", "2", "X",
                                     "005010X221A1") + "".join(body) + "\n" + seg("GE", "1", "2") + seg("IEA", "1", "000000002"))
    (out / "remits_835.x12").write_text(x835.replace(T, T + "\n"))

    # ---------------- CSV extract ----------------
    with (out / "claims.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["Claim Number", "Member ID", "Payer ID", "Rendering NPI", "CPT", "Modifier", "Diagnosis",
                    "Units", "POS", "Charge", "Date of Service", "Auth Number"])
        for i in range(args.claims // 2):
            base = rng.choice(rows)
            w.writerow([f"{args.prefix}C{today:%y%m%d}{i + 1:04d}", base[0], base[1], base[3], base[4], base[5] or "", base[6],
                        int(base[7]), base[8], f"{float(base[9]):.2f}",
                        (today - timedelta(days=rng.randint(2, 20))).strftime("%m/%d/%Y"), base[10] or ""])
    n_lines = sum(len(cl["lines"]) for cl in claims)
    denied = sum(1 for _, s, _, _ in remits if s == "4")
    print(f"837P: {len(claims)} claims / {n_lines} service lines -> {out / 'claims_837p.x12'}")
    print(f"835 : {len(remits)} claim payments ({denied} denied), total paid ${total_paid:,.2f} -> {out / 'remits_835.x12'}")
    print(f"CSV : {args.claims // 2} claims -> {out / 'claims.csv'}")


if __name__ == "__main__":
    main()

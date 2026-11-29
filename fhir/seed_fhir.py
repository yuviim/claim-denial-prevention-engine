#!/usr/bin/env python3
"""
Claims Shield — seed the local FHIR R4 server (HAPI, fhir/start_fhir_server.sh) with SYNTHETIC EHR data, as an
EHR's FHIR API would expose it. Source: the synthetic EHR in PostgreSQL (federation/seed_ehr.py), limited to
patients that have PENDING claims in Exasol (the population the connector syncs).

Resources (idempotent PUTs in transaction bundles, stable ids):
  Organization      one per payer            identifier urn:claims-shield:payer|<payer_id>
  Patient           pseudonymous, no names   identifier urn:claims-shield:mrn|<patient_id>
  Coverage          coverage episodes        payor -> Organization, period, type = plan type,
                                             subscriberId = member id (the connector deliberately does NOT keep it)
  ClaimResponse     use = preauthorization   preAuthRef = auth number, outcome/disposition, preAuthPeriod, CPT
  DocumentReference clinical documentation   type, docStatus final (signed) | preliminary, CPT, author NPI

    .venv/bin/python fhir/seed_fhir.py [--base http://<vm-ip>:8090/fhir]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx
import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "federation"))
sys.path.insert(0, str(ROOT / "udfs"))
import vm  # noqa: E402
from shield_db import connect  # noqa: E402

SYS_PAYER, SYS_MRN = "urn:claims-shield:payer", "urn:claims-shield:mrn"
CPT = "http://www.ama-assn.org/go/cpt"
NPI = "http://hl7.org/fhir/sid/us-npi"
DOC_LOINC = {"PROGRESS_NOTE": ("11506-3", "Progress note"), "OP_NOTE": ("11504-8", "Surgical operation note"),
             "IMAGING_REPORT": ("18748-4", "Diagnostic imaging study")}
PA_OUTCOME = {"APPROVED": "complete", "DENIED": "error", "PENDED": "queued"}


def org(payer_id, name):
    return {"resourceType": "Organization", "id": f"payer-{payer_id.lower()}", "active": True, "name": name,
            "identifier": [{"system": SYS_PAYER, "value": payer_id}],
            "type": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/organization-type", "code": "pay"}]}]}


def patient(pid):
    return {"resourceType": "Patient", "id": f"pt-{pid.lower()}", "active": True,
            "identifier": [{"use": "usual", "system": SYS_MRN, "value": pid}],
            "meta": {"tag": [{"system": "urn:claims-shield", "code": "synthetic"}]}}


def coverage(i, r):
    pid, payer, member, plan, eff, term, verified, source = r
    res = {"resourceType": "Coverage", "id": f"cov-{pid.lower()}-{payer.lower()}-{i}",
           "status": "cancelled" if term else "active",
           "beneficiary": {"reference": f"Patient/pt-{pid.lower()}"},
           "payor": [{"reference": f"Organization/payer-{payer.lower()}"}],
           "subscriberId": member,
           "type": {"coding": [{"system": "urn:claims-shield:plan-type", "code": plan}]},
           "period": {"start": eff.isoformat(), **({"end": term.isoformat()} if term else {})},
           "extension": [{"url": "urn:claims-shield:verification-source", "valueString": source},
                         {"url": "urn:claims-shield:verified-at", "valueDateTime": verified.isoformat()}]}
    return res


def preauth(r):
    auth, pid, payer, cpt, sfrom, sto, status, decided, npi = r
    return {"resourceType": "ClaimResponse", "id": f"pa-{auth.lower()}", "status": "active", "use": "preauthorization",
            "type": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/claim-type", "code": "professional"}]},
            "patient": {"reference": f"Patient/pt-{pid.lower()}"},
            "insurer": {"reference": f"Organization/payer-{payer.lower()}"},
            "requestor": {"identifier": {"system": NPI, "value": npi}} if npi else None,
            "created": (decided or sfrom).isoformat() + ("" if hasattr(decided or sfrom, "hour") else "T00:00:00Z"),
            "outcome": PA_OUTCOME.get(status, "queued"), "disposition": status, "preAuthRef": auth,
            "preAuthPeriod": {"start": sfrom.isoformat(), "end": sto.isoformat()},
            "addItem": [{"productOrService": {"coding": [{"system": CPT, "code": cpt}]}}]}


def document(r):
    doc_id, pid, svc, doc_type, cpt, signed, signed_at, npi = r
    loinc = DOC_LOINC.get(doc_type)
    coding = [{"system": "urn:claims-shield:doc-type", "code": doc_type}]
    if loinc:
        coding.insert(0, {"system": "http://loinc.org", "code": loinc[0], "display": loinc[1]})
    res = {"resourceType": "DocumentReference", "id": f"doc-{str(doc_id).lower()}", "status": "current",
           "docStatus": "final" if signed else "preliminary", "type": {"coding": coding},
           "subject": {"reference": f"Patient/pt-{pid.lower()}"},
           "date": (signed_at.isoformat() + "Z") if signed_at else f"{svc.isoformat()}T00:00:00Z",
           "author": [{"identifier": {"system": NPI, "value": npi}}] if npi else [],
           "context": {"period": {"start": svc.isoformat(), "end": svc.isoformat()},
                       **({"event": [{"coding": [{"system": CPT, "code": cpt}]}]} if cpt else {})},
           "content": [{"attachment": {"contentType": "text/plain", "title": f"{doc_type} {svc.isoformat()}"}}]}
    return res


def clean(d):
    return {k: v for k, v in d.items() if v is not None}


def post_bundles(client, base, resources, batch=100):
    for i in range(0, len(resources), batch):
        entries = [{"resource": clean(r), "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}}
                   for r in resources[i:i + batch]]
        r = client.post(base, json={"resourceType": "Bundle", "type": "transaction", "entry": entries},
                        headers={"Content-Type": "application/fhir+json"}, timeout=300)
        if r.status_code >= 300:
            raise SystemExit(f"bundle failed {r.status_code}: {r.text[:500]}")


def seed(base, patients=None, quiet=False):
    """Full seed (patients=None: all pending-claim patients + payer Organizations, as admin), or incremental:
    only the given patients (Organizations already exist) - used by the sync loop, no Exasol admin access."""
    if patients is None:
        pending = sorted(connect().execute(
            "SELECT DISTINCT patient_id FROM STARTER_KIT.CLAIMS WHERE status = 'PENDING'").fetchcol())
        payers = connect().execute("SELECT payer_id, name FROM STARTER_KIT.PAYERS").fetchall()
    else:
        pending, payers = sorted(patients), []
    if not pending:
        return {}
    with psycopg.connect(**vm.pg_admin_params()) as pg:
        cov = pg.execute("SELECT * FROM ehr.patient_coverage WHERE patient_id = ANY(%s) "
                         "ORDER BY patient_id, effective_date", (pending,)).fetchall()
        auths = pg.execute("SELECT * FROM ehr.prior_authorizations WHERE patient_id = ANY(%s)", (pending,)).fetchall()
        docs = pg.execute("SELECT * FROM ehr.clinical_documents WHERE patient_id = ANY(%s)", (pending,)).fetchall()
    resources = [org(p, n) for p, n in payers] + [patient(p) for p in pending]
    resources += [coverage(i, r) for i, r in enumerate(cov)]
    resources += [preauth(r) for r in auths] + [document(r) for r in docs]
    t = time.perf_counter()
    with httpx.Client() as client:
        post_bundles(client, base, resources)
        counts = {rt: client.get(f"{base}/{rt}", params={"_summary": "count"}).json()["total"]
                  for rt in ("Organization", "Patient", "Coverage", "ClaimResponse", "DocumentReference")}
    if not quiet:
        print(f"seeded {len(resources):,} resources in {time.perf_counter() - t:.0f}s -> {base}")
        print("server totals:", counts)
    return counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=f"http://{vm.vm_ip()}:8090/fhir")
    seed(ap.parse_args().base)


if __name__ == "__main__":
    main()

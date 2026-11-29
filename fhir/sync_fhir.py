#!/usr/bin/env python3
"""
Claims Shield — FHIR R4 connector: EHR FHIR API -> Exasol schema FHIR (minimum necessary).

For the pending-claim population (patients with PENDING claims in Exasol):
  1. resolve each patient on the FHIR server by MRN identifier   Patient?identifier=<system>|<mrn>
  2. pull per patient (EHRs like Epic require a patient filter):
       Coverage?patient=...                                       payer, plan, period, status
       ClaimResponse?patient=...&use=preauthorization             auth number, CPT, disposition, period
       DocumentReference?patient=...                              type, signed (docStatus=final), dates, author NPI
  3. keep only what the denial checks need (no names, DOB, addresses, member/subscriber IDs) and replace this
     source's rows in FHIR.* in ONE Exasol transaction; record the run in FHIR.SYNC_RUNS and SHIELD_LOG
Payers are mapped from Organization.identifier (configured system) or, failing that, Organization.name.

    .venv/bin/python fhir/sync_fhir.py                          # source local-hapi, once
    .venv/bin/python fhir/sync_fhir.py --loop 900               # every 15 min
    .venv/bin/python fhir/sync_fhir.py --source epic-sandbox --fhir-patient <id> [...]
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pyexasol

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "federation"))
sys.path.insert(0, str(ROOT / "streaming"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fhir_client import FHIRClient, FHIRError, SmartBackendAuth  # noqa: E402

CRED = Path.home() / ".exasol-starter-kit/credentials"
CPT = "http://www.ama-assn.org/go/cpt"
NPI = "http://hl7.org/fhir/sid/us-npi"
RUNNING = True


def _stop(*_):
    global RUNNING
    RUNNING = False


def load_source(name):
    cfg = json.loads((ROOT / "fhir/sources.json").read_text())[name]
    if "{vm_ip}" in cfg["base"]:
        import vm
        cfg["base"] = cfg["base"].replace("{vm_ip}", vm.vm_ip())
    return cfg


def make_client(cfg):
    auth = None
    if cfg["auth"] == "smart-backend":
        client_id = (CRED / cfg["client_id_file"]).read_text().strip()
        auth = SmartBackendAuth.from_files(cfg["token_url"], client_id, CRED / cfg["private_key_file"],
                                           kid=cfg.get("kid"), alg=cfg.get("alg", "RS384"), scope=cfg.get("scope"))
    return FHIRClient(cfg["base"], auth)


def exa():
    pw = (CRED / "claims_shield_fhir_password").read_text().strip()
    return pyexasol.connect(dsn="127.0.0.1:8563", user="claims_shield_fhir", password=pw, encryption=True,
                            websocket_sslopt={"cert_reqs": 0}, autocommit=False, compression=True)


def coding(cc, system):
    for c in (cc or {}).get("coding", []):
        if c.get("system") == system:
            return c.get("code")
    return None


def first_code(cc):
    cs = (cc or {}).get("coding", [])
    return cs[0].get("code") if cs else None


def d(s):
    return s[:10] if s else None


def ts(s):
    return s[:19].replace("T", " ") if s else None


class PayerResolver:
    def __init__(self, client, system, payers):
        self.client, self.system, self.cache = client, system, {}
        self.by_name = {n.lower(): p for p, n in payers}

    def __call__(self, ref):
        if not ref:
            return None
        if ref not in self.cache:
            try:
                org = self.client.read(ref)
            except FHIRError:
                org = {}
            pid = next((i.get("value") for i in org.get("identifier", []) if self.system and i.get("system") == self.system),
                       None)
            self.cache[ref] = pid or self.by_name.get((org.get("name") or "").lower())
        return self.cache[ref]


def literal(conn, v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, datetime):
        return f"TIMESTAMP {conn.format.quote(v.strftime('%Y-%m-%d %H:%M:%S'))}"
    return conn.format.quote(str(v))


def insert_rows(conn, table, rows, batch=500):
    """Multi-row INSERT with quoted literals (pyexasol's HTTP IMPORT transport is unavailable on Exasol nano)."""
    for i in range(0, len(rows), batch):
        values = ",\n".join("(" + ", ".join(literal(conn, v) for v in r) + ")" for r in rows[i:i + batch])
        conn.execute(f"INSERT INTO FHIR.{table} VALUES {values}")


def chunks(xs, n):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def sync(source, cfg, explicit_patients=None):
    started = datetime.now(timezone.utc).replace(tzinfo=None)
    run_id = f"{source}-{started:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    t0 = time.perf_counter()
    conn = exa()
    busy = conn.execute("SELECT COUNT(*) FROM FHIR.SYNC_RUNS WHERE fhir_source = {s} AND run_status = 'RUNNING' "
                        "AND started_at > ADD_MINUTES(CURRENT_TIMESTAMP, -15)", {"s": source}).fetchval()
    if busy:                                  # another sync of this source is in flight: don't race it
        conn.close()
        return {"skipped": "another sync of this source is running", "source": source}
    log_conn = exa()
    log_conn.set_autocommit(True)
    from common import ShieldLogger
    log = ShieldLogger("fhir-sync", log_conn)
    # all timestamps from the database clock (DBTIMEZONE), so ages computed in SQL are consistent
    conn.execute("INSERT INTO FHIR.SYNC_RUNS (run_id, fhir_source, base_url, started_at, run_status) "
                 "VALUES ({r}, {s}, {b}, CURRENT_TIMESTAMP, 'RUNNING')", {"r": run_id, "s": source, "b": cfg["base"]})
    conn.commit()
    client = make_client(cfg)
    try:
        payers = conn.execute("SELECT DISTINCT payer_id FROM STARTER_KIT.CLAIMS").fetchcol()
        payer_names = [(p, p) for p in payers]
        resolve_payer = PayerResolver(client, cfg.get("payer_identifier_system"), payer_names)

        # 1. patients
        links = {}                                   # fhir patient id -> claims shield patient id
        if explicit_patients:
            links = {fid: fid[:10] for fid in explicit_patients}
            wanted = list(explicit_patients)
        else:
            wanted = conn.execute("SELECT DISTINCT patient_id FROM STARTER_KIT.CLAIMS WHERE status = 'PENDING' "
                                  "ORDER BY 1").fetchcol()
            system = cfg["patient_identifier_system"]
            for batch in chunks(wanted, cfg.get("batch", 1)):
                ident = ",".join(f"{system}|{m}" for m in batch)
                for p in client.search("Patient", {"identifier": ident, "_count": 500}):
                    mrn = next((i["value"] for i in p.get("identifier", []) if i.get("system") == system), None)
                    if mrn:
                        links[p["id"]] = mrn
        fids = list(links)

        # 2. clinical / financial resources per patient batch
        cov, pa, docs = [], [], []
        now = datetime.fromisoformat(str(conn.execute("SELECT CURRENT_TIMESTAMP").fetchval())[:19])
        for batch in chunks(fids, cfg.get("batch", 1)):
            pref = ",".join(f"Patient/{f}" for f in batch)
            if "Coverage" in cfg["resources"]:
                for r in client.search("Coverage", {"patient": pref, "_count": 500}):
                    pat = links.get(r.get("beneficiary", {}).get("reference", "").split("/")[-1])
                    ext = {e.get("url"): e for e in r.get("extension", [])}
                    cov.append((source, r["id"], pat, resolve_payer((r.get("payor") or [{}])[0].get("reference")),
                                first_code(r.get("type")), r.get("status"), d(r.get("period", {}).get("start")),
                                d(r.get("period", {}).get("end")),
                                ext.get("urn:claims-shield:verification-source", {}).get("valueString"),
                                ts(r.get("meta", {}).get("lastUpdated")), now))
            if "ClaimResponse" in cfg["resources"]:
                for r in client.search("ClaimResponse", {"patient": pref, "use": "preauthorization", "_count": 500}):
                    pat = links.get(r.get("patient", {}).get("reference", "").split("/")[-1])
                    cpt = next((coding(a.get("productOrService"), CPT) for a in r.get("addItem", [])), None)
                    per = r.get("preAuthPeriod", {})
                    pa.append((source, r["id"], pat, resolve_payer(r.get("insurer", {}).get("reference")),
                               r.get("preAuthRef"), cpt, r.get("disposition"), r.get("outcome"), d(per.get("start")),
                               d(per.get("end")), ts(r.get("created")), now))
            if "DocumentReference" in cfg["resources"]:
                for r in client.search("DocumentReference", {"patient": pref, "_count": 500}):
                    pat = links.get(r.get("subject", {}).get("reference", "").split("/")[-1])
                    ctx = r.get("context", {})
                    cpt = next((coding(e, CPT) for e in ctx.get("event", [])), None)
                    npi = next((a.get("identifier", {}).get("value") for a in r.get("author", [])
                                if a.get("identifier", {}).get("system") == NPI), None)
                    docs.append((source, r["id"], pat, coding(r.get("type"), "urn:claims-shield:doc-type")
                                 or first_code(r.get("type")), coding(r.get("type"), "http://loinc.org"), cpt,
                                 r.get("docStatus") == "final", ts(r.get("date")), d(ctx.get("period", {}).get("start")),
                                 npi, now))

        # 3. replace this source's rows atomically
        link_rows = [(source, mrn, fid, now) for fid, mrn in links.items()]
        for table, rows in (("PATIENT_LINK", link_rows), ("COVERAGE", cov), ("PREAUTH", pa), ("DOCUMENT", docs)):
            conn.execute(f"DELETE FROM FHIR.{table} WHERE fhir_source = {{s}}", {"s": source})
            if rows:
                insert_rows(conn, table, rows)
        ms = (time.perf_counter() - t0) * 1000
        conn.execute("""UPDATE FHIR.SYNC_RUNS SET finished_at = CURRENT_TIMESTAMP, run_status = 'OK', patients = {p},
                        resolved = {r}, coverage = {c}, preauth = {a}, documents = {d}, http_calls = {h},
                        duration_ms = {ms} WHERE run_id = {id}""",
                     {"p": len(wanted), "r": len(links), "c": len(cov), "a": len(pa), "d": len(docs),
                      "h": client.calls, "ms": ms, "id": run_id})
        conn.commit()
        summary = {"run_id": run_id, "patients": len(wanted), "resolved": len(links), "coverage": len(cov),
                   "preauth": len(pa), "documents": len(docs), "http_calls": client.calls}
        log.log("sync_ok", duration_ms=ms, details=dict(summary, source=source))
        return summary
    except Exception as exc:
        conn.rollback()
        conn.execute("UPDATE FHIR.SYNC_RUNS SET finished_at = CURRENT_TIMESTAMP, run_status = 'FAILED', "
                     "error_text = {e}, http_calls = {h} WHERE run_id = {id}",
                     {"e": str(exc)[:2000], "h": client.calls, "id": run_id})
        conn.commit()
        log.log("sync_failed", level="ERROR", details={"run_id": run_id, "source": source, "error": str(exc)[:500]})
        raise
    finally:
        client.close()
        conn.close()
        log_conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="local-hapi")
    ap.add_argument("--loop", type=float, default=0, help="seconds between syncs (0 = once)")
    ap.add_argument("--fhir-patient", nargs="*", help="explicit FHIR Patient ids (sandboxes without our MRNs)")
    ap.add_argument("--reseed-local", action="store_true",
                    help="local demo only: refresh the stand-in HAPI 'EHR' from the PostgreSQL EHR before each sync "
                         "(a real EHR already holds every patient)")
    args = ap.parse_args()
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    cfg = load_source(args.source)
    if args.reseed_local and cfg["auth"] != "none":
        raise SystemExit("--reseed-local is only for the local demo server")
    while True:
        try:
            if args.reseed_local:          # incremental: only pending patients the FHIR server doesn't have yet
                from seed_fhir import seed
                c = exa()
                new_pts = c.execute("SELECT DISTINCT patient_id FROM STARTER_KIT.CLAIMS WHERE status = 'PENDING' "
                                    "AND patient_id NOT IN (SELECT patient_id FROM FHIR.PATIENT_LINK "
                                    "WHERE fhir_source = {s})", {"s": args.source}).fetchcol()
                c.close()
                if new_pts:
                    seed(cfg["base"], patients=new_pts, quiet=True)
            print(json.dumps(sync(args.source, cfg, args.fhir_patient)), flush=True)
        except Exception as exc:
            print(f"sync failed: {exc}", file=sys.stderr, flush=True)
            if not args.loop:
                raise SystemExit(1)
        if not args.loop:
            return
        for _ in range(int(args.loop * 10)):
            if not RUNNING:
                return
            time.sleep(0.1)


if __name__ == "__main__":
    main()

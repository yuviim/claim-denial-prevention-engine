#!/usr/bin/env python3
"""
Claims Shield — EHR charge-capture simulator: publishes new 837P-style claims to Kafka `claims.submitted`.

Each event is built from a real adjudicated claim used as a template (so patient / provider / payer /
code combinations are realistic), re-dated to the last few days and given a new claim ID. A share of
events carries the real-world defects Claims Shield is built to catch:
  missing prior auth, deleted ICD-10 code (M54.5 / K21.0), wrong laterality modifier,
  stale payer (coverage ended -> eligibility gap), late filing.

    .venv/bin/python streaming/claim_simulator.py --rate 2 --count 60          # 2 claims/s, 60 claims
    .venv/bin/python streaming/claim_simulator.py --rate 5 --seconds 120 --defect-rate 0.3
"""
from __future__ import annotations

import argparse
import json
import random
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from confluent_kafka import Producer

from common import TOPIC_IN, ShieldLogger, bootstrap, exasol

LEGACY = {"M54.50": "M54.5", "K21.00": "K21.0"}


def load_templates(conn, n=3000):
    cols = ["CLAIM_ID", "PATIENT_ID", "PAYER_ID", "PROVIDER_ID", "CODER_ID", "CPT_CODE", "MODIFIER", "ICD10_CODE",
            "UNITS", "PLACE_OF_SERVICE", "AMOUNT", "PRIOR_AUTH_NUMBER"]
    rows = conn.execute(f"""SELECT {', '.join(cols)} FROM STARTER_KIT.CLAIMS
                            WHERE status = 'PAID' ORDER BY RANDOM() LIMIT {int(n)}""").fetchall()
    return [dict(zip(cols, r)) for r in rows]


def make_event(t, rng, defect_rate, payers, seq):
    claim = {
        # CLM9 + seconds (wraps every ~11.5 days) + per-second sequence: numeric, 12 chars, unique <=100/s
        "claim_id": f"CLM9{int(time.time()) % 10**6:06d}{seq % 100:02d}",
        "patient_id": t["PATIENT_ID"], "payer_id": t["PAYER_ID"], "provider_id": t["PROVIDER_ID"],
        "coder_id": t["CODER_ID"], "cpt_code": t["CPT_CODE"], "modifier": t["MODIFIER"],
        "icd10_code": t["ICD10_CODE"], "units": int(float(t["UNITS"] or 1)), "place_of_service": t["PLACE_OF_SERVICE"],
        "amount": round(float(t["AMOUNT"]) * rng.uniform(0.92, 1.08), 2),
        "service_date": (date.today() - timedelta(days=rng.randint(0, 6))).isoformat(),
        "prior_auth_number": t["PRIOR_AUTH_NUMBER"],
    }
    defect = None
    if rng.random() < defect_rate:
        options = []
        if claim["prior_auth_number"]:
            options.append("missing_prior_auth")
        if claim["icd10_code"] in LEGACY:
            options.append("deleted_icd")
        if claim["modifier"] in ("RT", "LT"):
            options.append("wrong_laterality")
        options += ["stale_payer", "late_filing"]
        defect = rng.choice(options)
        if defect == "missing_prior_auth":
            claim["prior_auth_number"] = None
        elif defect == "deleted_icd":
            claim["icd10_code"] = LEGACY[claim["icd10_code"]]
        elif defect == "wrong_laterality":
            claim["modifier"] = "LT" if claim["modifier"] == "RT" else "RT"
        elif defect == "stale_payer":
            claim["payer_id"] = rng.choice([p for p in payers if p != claim["payer_id"]])
        elif defect == "late_filing":
            claim["service_date"] = (date.today() - timedelta(days=rng.randint(200, 400))).isoformat()
    return {"event_id": str(uuid.uuid4()), "event_type": "claim.submitted", "schema_version": 1,
            "event_ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "source": "ehr-charge-capture", "simulated_defect": defect, "claim": claim}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=float, default=2.0, help="claims per second")
    ap.add_argument("--count", type=int, default=0, help="stop after N claims (0 = use --seconds)")
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--defect-rate", type=float, default=0.25)
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    rng = random.Random(args.seed)

    conn = exasol()
    log = ShieldLogger("claim-simulator", conn)
    templates = load_templates(conn)
    payers = [r[0] for r in conn.execute("SELECT payer_id FROM STARTER_KIT.PAYERS").fetchall()]
    producer = Producer({"bootstrap.servers": bootstrap(), "client.id": "ehr-charge-capture",
                         "enable.idempotence": True, "linger.ms": 20, "compression.type": "lz4"})
    delivered = {"ok": 0, "err": 0}

    def on_delivery(err, _msg):
        delivered["err" if err else "ok"] += 1

    total = args.count or int(args.rate * args.seconds)
    log.log("simulator_started", details={"bootstrap": bootstrap(), "rate": args.rate, "planned": total,
                                         "defect_rate": args.defect_rate})
    defects = {}
    t0 = time.time()
    for i in range(total):
        ev = make_event(rng.choice(templates), rng, args.defect_rate, payers, i)
        defects[ev["simulated_defect"] or "clean"] = defects.get(ev["simulated_defect"] or "clean", 0) + 1
        producer.produce(TOPIC_IN, key=ev["claim"]["claim_id"], value=json.dumps(ev).encode(),
                         on_delivery=on_delivery)
        producer.poll(0)
        sleep = t0 + (i + 1) / args.rate - time.time()
        if sleep > 0:
            time.sleep(sleep)
    producer.flush(15)
    log.log("simulator_finished", duration_ms=(time.time() - t0) * 1000,
            details={"published": delivered["ok"], "failed": delivered["err"], "mix": defects})
    conn.close()


if __name__ == "__main__":
    main()

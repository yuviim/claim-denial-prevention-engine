#!/usr/bin/env python3
"""
Claims Shield — Kafka stream processor: claims.submitted -> Exasol (score in-database) -> claims.scored / alerts.

Loop:
  1. poll up to --max-batch events or --max-wait seconds from `claims.submitted`
  2. validate each event (schema + referential checks against Exasol reference data);
     invalid -> `claims.dlq` with the reason
  3. one Exasol transaction: MERGE claims (idempotent on claim_id, status PENDING) + MERGE stream_ingest
     (topic/partition/offset lineage), then EXECUTE SCRIPT shield_score_stream_batch -> the 3 PYSHIELD UDFs
     score the batch in-database with the same library as the Pre-Submit Queue; COMMIT
  4. publish every decision to `claims.scored` and BLOCKs to `claims.alerts` (key = claim_id)
  5. commit Kafka offsets (after the DB commit -> at-least-once; replays are deduplicated by the MERGEs)
Every batch is logged to STARTER_KIT.SHIELD_LOG with latency, counts and the route mix.

    .venv/bin/python streaming/stream_processor.py                 # run until Ctrl-C
"""
from __future__ import annotations

import argparse
import json
import signal
import time
from datetime import date, datetime, timezone

from confluent_kafka import Consumer, Producer

from common import CONNECTION_LOST, TOPIC_ALERTS, TOPIC_DLQ, TOPIC_IN, TOPIC_SCORED, ShieldLogger, Timer, bootstrap, exasol

REQUIRED = ["claim_id", "patient_id", "payer_id", "provider_id", "cpt_code", "icd10_code", "place_of_service",
            "amount", "service_date"]
RUNNING = True


def _stop(*_):
    global RUNNING
    RUNNING = False


class Reference:
    """Reference data for validation, refreshed every 5 minutes."""

    def __init__(self, conn):
        self.conn, self.loaded = conn, 0

    def refresh(self):
        if time.time() - self.loaded < 300:
            return
        q = lambda sql: {r[0] for r in self.conn.execute(sql).fetchall()}   # noqa: E731
        self.patients = q("SELECT patient_id FROM STARTER_KIT.CLAIMS GROUP BY patient_id")
        self.payers = q("SELECT payer_id FROM STARTER_KIT.PAYERS")
        self.providers = q("SELECT provider_id FROM STARTER_KIT.PROVIDERS")
        self.coders = q("SELECT coder_id FROM STARTER_KIT.CODERS")
        self.cpts = q("SELECT code FROM STARTER_KIT.CODE_REFERENCE WHERE code_system = 'CPT'")
        self.loaded = time.time()


def validate(ev, ref):
    c = ev.get("claim") if isinstance(ev, dict) else None
    if not isinstance(c, dict):
        return "missing claim object"
    missing = [f for f in REQUIRED if c.get(f) in (None, "")]
    if missing:
        return "missing fields: " + ", ".join(missing)
    if not (isinstance(c["claim_id"], str) and len(c["claim_id"]) <= 12):
        return "claim_id must be a string of at most 12 characters"
    try:
        float(c["amount"])
        date.fromisoformat(c["service_date"])
    except (TypeError, ValueError):
        return "amount / service_date not parseable"
    for field, known in (("patient_id", ref.patients), ("payer_id", ref.payers), ("provider_id", ref.providers),
                         ("cpt_code", ref.cpts)):
        if c[field] not in known:
            return f"unknown {field} {c[field]}"
    if c.get("coder_id") and c["coder_id"] not in ref.coders:
        return f"unknown coder_id {c['coder_id']}"
    return None


def _lit(conn, v):
    return "NULL" if v is None or v == "" else conn.format.quote(str(v))


def ingest_and_score(conn, batch_id, rows):
    """rows: [(event, msg)] -> list of decision dicts. One transaction."""
    claims_values, ingest_values = [], []
    for ev, msg in rows:
        c = ev["claim"]
        claims_values.append("(" + ", ".join([
            _lit(conn, c["claim_id"]), _lit(conn, c["patient_id"]), _lit(conn, c["payer_id"]),
            _lit(conn, c["provider_id"]), _lit(conn, c.get("coder_id")), _lit(conn, c["cpt_code"]),
            _lit(conn, c.get("modifier")), _lit(conn, c["icd10_code"]), str(int(c.get("units") or 1)),
            _lit(conn, c["place_of_service"]), f"{float(c['amount']):.2f}",
            f"DATE {conn.format.quote(c['service_date'])}", _lit(conn, c.get("prior_auth_number"))]) + ")")
        ets = (ev.get("event_ts") or "").replace("T", " ")[:23]
        ingest_values.append("(" + ", ".join([
            _lit(conn, c["claim_id"]), _lit(conn, batch_id), _lit(conn, msg.topic()), str(msg.partition()),
            str(msg.offset()), f"CAST({_lit(conn, ets)} AS TIMESTAMP)" if ets else "NULL"]) + ")")
    conn.execute(f"""MERGE INTO STARTER_KIT.CLAIMS t USING (
        SELECT * FROM (VALUES {', '.join(claims_values)}) AS v(claim_id, patient_id, payer_id, provider_id, coder_id,
            cpt_code, modifier, icd10_code, units, place_of_service, amount, service_date, prior_auth_number)) s
        ON t.claim_id = s.claim_id
        WHEN NOT MATCHED THEN INSERT (claim_id, patient_id, payer_id, provider_id, coder_id, cpt_code, modifier,
            icd10_code, units, place_of_service, amount, service_date, prior_auth_number, status)
        VALUES (s.claim_id, s.patient_id, s.payer_id, s.provider_id, s.coder_id, s.cpt_code, s.modifier,
            s.icd10_code, s.units, s.place_of_service, s.amount, s.service_date, s.prior_auth_number, 'PENDING')""")
    conn.execute(f"""MERGE INTO STARTER_KIT.STREAM_INGEST t USING (
        SELECT * FROM (VALUES {', '.join(ingest_values)}) AS v(claim_id, batch_id, topic, kafka_partition,
            kafka_offset, event_ts)) s
        ON t.claim_id = s.claim_id
        WHEN NOT MATCHED THEN INSERT (claim_id, batch_id, topic, kafka_partition, kafka_offset, event_ts)
        VALUES (s.claim_id, s.batch_id, s.topic, s.kafka_partition, s.kafka_offset, s.event_ts)""")
    st = conn.execute("EXECUTE SCRIPT STARTER_KIT.shield_score_stream_batch({b})", {"b": batch_id})
    cols = [c.lower() for c in st.column_names()]
    decisions = [dict(zip(cols, r)) for r in st.fetchall()]
    conn.commit()
    return decisions


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-batch", type=int, default=200)
    ap.add_argument("--max-wait", type=float, default=2.0)
    ap.add_argument("--group", default="claims-shield-scorer")
    args = ap.parse_args()
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    conn = exasol(autocommit=False)
    log_conn = exasol()                      # separate autocommit connection: logs survive a batch rollback
    log = ShieldLogger("stream-processor", log_conn)
    ref = Reference(conn)
    ref.refresh()
    consumer = Consumer({"bootstrap.servers": bootstrap(), "group.id": args.group, "enable.auto.commit": False,
                         "auto.offset.reset": "earliest", "client.id": "claims-shield-processor"})
    producer = Producer({"bootstrap.servers": bootstrap(), "enable.idempotence": True, "linger.ms": 10,
                         "compression.type": "lz4"})
    consumer.subscribe([TOPIC_IN])
    log.log("processor_started", details={"bootstrap": bootstrap(), "group": args.group, "max_batch": args.max_batch})
    seq, last_log = 0, time.time()
    while RUNNING:
        msgs = consumer.consume(num_messages=args.max_batch, timeout=args.max_wait)
        msgs = [m for m in msgs if m.error() is None]
        if not msgs:
            if time.time() - last_log > 60:          # liveness for the Integrations screen
                log.log("heartbeat", level="DEBUG", details={"batches": seq})
                last_log = time.time()
            continue
        last_log = time.time()
        seq += 1
        batch_id = f"b-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{seq:05d}"
        ref.refresh()
        good, rejected = [], 0
        for m in msgs:
            try:
                ev = json.loads(m.value())
                reason = validate(ev, ref)
            except ValueError:
                ev, reason = None, "invalid JSON"
            if reason:
                rejected += 1
                producer.produce(TOPIC_DLQ, key=m.key(), value=json.dumps(
                    {"reason": reason, "source_topic": m.topic(), "partition": m.partition(), "offset": m.offset(),
                     "payload": (m.value() or b"")[:4000].decode(errors="replace")}).encode())
                log.log("event_rejected", level="WARN", details={"reason": reason, "offset": m.offset()})
            else:
                good.append((ev, m))
        decisions, err = [], None
        with Timer() as t_db:
            if good:
                for attempt in (1, 2):
                    try:
                        decisions = ingest_and_score(conn, batch_id, good)
                        err = None
                        break
                    except Exception as exc:
                        conn.rollback()
                        err = str(exc)[:500]
                        # database restarted / session dropped: retry the whole batch once on a fresh session
                        # (offsets are not committed yet and the MERGEs are idempotent, so this is safe)
                        if attempt == 1 and isinstance(exc, CONNECTION_LOST):
                            log.log("db_reconnected", level="WARN", details={"batch_id": batch_id})
                            continue
                        break
        if err:
            log.log("batch_failed", level="ERROR", details={"batch_id": batch_id, "events": len(good), "error": err})
            consumer.close()   # do NOT commit offsets: the batch is re-delivered after restart
            raise SystemExit(1)
        now = datetime.now(timezone.utc)
        lag_ms = []
        ev_ts = {ev["claim"]["claim_id"]: ev.get("event_ts") for ev, _ in good}
        mix = {}
        for d in decisions:
            mix[d["recommended_action"]] = mix.get(d["recommended_action"], 0) + 1
            payload = dict(d, batch_id=batch_id, scored_at=now.isoformat(timespec="milliseconds"))
            producer.produce(TOPIC_SCORED, key=d["claim_id"], value=json.dumps(payload, default=str).encode())
            if d["recommended_action"] == "BLOCK":
                producer.produce(TOPIC_ALERTS, key=d["claim_id"], value=json.dumps(payload, default=str).encode())
            if ev_ts.get(d["claim_id"]):
                lag_ms.append((now - datetime.fromisoformat(ev_ts[d["claim_id"]])).total_seconds() * 1000)
        producer.flush(10)
        consumer.commit(asynchronous=False)
        log.log("batch_scored", duration_ms=t_db.ms, details={
            "batch_id": batch_id, "events": len(msgs), "scored": len(decisions), "rejected": rejected, "routes": mix,
            "end_to_end_ms_p50": round(sorted(lag_ms)[len(lag_ms) // 2], 1) if lag_ms else None,
            "end_to_end_ms_max": round(max(lag_ms), 1) if lag_ms else None})
    consumer.close()
    log.log("processor_stopped")


if __name__ == "__main__":
    main()

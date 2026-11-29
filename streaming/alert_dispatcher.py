#!/usr/bin/env python3
"""
Claims Shield — alert dispatcher.

Every --interval seconds:
  1. EXECUTE SCRIPT STARTER_KIT.shield_evaluate_alerts()   (rules evaluated IN Exasol, deduplicated)
  2. KAFKA channel: publish new events to `claims.alerts` (type=rule_alert, key=dedupe_key)
  3. SLACK channel: if a webhook is configured, post ONE message per cycle summarising undelivered events
     fired in the last 24 h (max 10 listed) - a backlog never floods the channel
  4. heartbeat to SHIELD_LOG (with slack_configured) so Screen 8 shows dispatcher + channel status

Slack webhook (a secret - never stored in the database or app code):
  ~/.exasol-starter-kit/credentials/slack_webhook_url   (mode 600), or env SHIELD_SLACK_WEBHOOK
Messages carry claim ID, payer, CPT, amount and the rule - no patient data.

    .venv/bin/python streaming/alert_dispatcher.py [--interval 30] [--once]
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import time
import urllib.request
from pathlib import Path

from confluent_kafka import Producer

from common import TOPIC_ALERTS, ShieldLogger, Timer, bootstrap, exasol

WEBHOOK_FILE = Path.home() / ".exasol-starter-kit/credentials/slack_webhook_url"
SEV_ICON = {"CRITICAL": ":rotating_light:", "WARNING": ":warning:", "INFO": ":information_source:"}
RUNNING = True


def _stop(*_):
    global RUNNING
    RUNNING = False


def slack_webhook() -> str | None:
    url = os.getenv("SHIELD_SLACK_WEBHOOK") or (WEBHOOK_FILE.read_text().strip() if WEBHOOK_FILE.exists() else "")
    if not url:
        return None
    if url.startswith("https://hooks.slack.com/") or (os.getenv("SHIELD_SLACK_WEBHOOK") and
                                                       url.startswith(("http://127.0.0.1", "http://localhost"))):
        return url
    raise SystemExit("slack webhook must be an https://hooks.slack.com/ URL")


def rows(conn, sql, params=None):
    st = conn.execute(sql, params or {})
    cols = [c.lower() for c in st.column_names()]
    return [dict(zip(cols, r)) for r in st.fetchall()]


def cycle(conn, producer, log, webhook):
    with Timer() as t:
        fired = {r["rule_id"]: int(r["new_events"]) for r in rows(conn, "EXECUTE SCRIPT STARTER_KIT.shield_evaluate_alerts()")}
    # --- Kafka
    pending = rows(conn, """SELECT event_id, rule_id, dedupe_key, TO_CHAR(fired_at, 'YYYY-MM-DD HH24:MI:SS') AS fired_at,
                                   severity, title, claim_id, payer_id, amount, metric_value
                            FROM STARTER_KIT.ALERT_EVENTS
                            WHERE channels LIKE '%KAFKA%' AND kafka_sent_at IS NULL ORDER BY event_id LIMIT 500""")
    for e in pending:
        producer.produce(TOPIC_ALERTS, key=e["dedupe_key"], value=json.dumps(dict(e, type="rule_alert"), default=str).encode())
    if pending:
        producer.flush(10)
        ids = ",".join(str(int(e["event_id"])) for e in pending)
        conn.execute(f"UPDATE STARTER_KIT.ALERT_EVENTS SET kafka_sent_at = CURRENT_TIMESTAMP WHERE event_id IN ({ids})")
    # --- Slack (one summary message per cycle)
    slack_sent, slack_err = 0, None
    if webhook:
        todo = rows(conn, """SELECT event_id, severity, title FROM STARTER_KIT.ALERT_EVENTS
                             WHERE channels LIKE '%SLACK%' AND slack_sent_at IS NULL AND status = 'OPEN'
                               AND fired_at >= ADD_HOURS(CURRENT_TIMESTAMP, -24)
                             ORDER BY DECODE(severity, 'CRITICAL', 1, 'WARNING', 2, 3), event_id LIMIT 200""")
        if todo:
            lines = [f"{SEV_ICON.get(e['severity'], '')} {e['title']}" for e in todo[:10]]
            more = f"\n…and {len(todo) - 10} more in Claims Shield → Rules & Alerts" if len(todo) > 10 else ""
            body = {"text": f"*Claims Shield: {len(todo)} new alert(s)*\n" + "\n".join(lines) + more}
            ids = ",".join(str(int(e["event_id"])) for e in todo)
            try:
                req = urllib.request.Request(webhook, data=json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    r.read()
                conn.execute(f"UPDATE STARTER_KIT.ALERT_EVENTS SET slack_sent_at = CURRENT_TIMESTAMP, slack_error = NULL "
                             f"WHERE event_id IN ({ids})")
                slack_sent = len(todo)
            except Exception as exc:          # keep undelivered; retried next cycle
                slack_err = f"{type(exc).__name__}: {str(exc)[:200]}"
                conn.execute(f"UPDATE STARTER_KIT.ALERT_EVENTS SET slack_error = {{e}} WHERE event_id IN ({ids})",
                             {"e": slack_err})
    new = sum(fired.values())
    if new or pending or slack_sent or slack_err:
        log.log("alerts_dispatched", level="WARN" if slack_err else "INFO", duration_ms=t.ms,
                details={"fired": fired, "kafka": len(pending), "slack": slack_sent, "slack_error": slack_err})
    return new


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=30)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    conn = exasol()
    log = ShieldLogger("alert-dispatcher", conn)
    producer = Producer({"bootstrap.servers": bootstrap(), "enable.idempotence": True, "client.id": "claims-shield-alerts"})
    webhook = slack_webhook()
    log.log("dispatcher_started", details={"interval_s": args.interval, "slack_configured": bool(webhook)})
    last_beat = 0.0
    while RUNNING:
        try:
            cycle(conn, producer, log, webhook)
        except Exception as exc:
            log.log("dispatch_failed", level="ERROR", details={"error": str(exc)[:500]})
        if time.time() - last_beat > 60:
            log.log("heartbeat", level="DEBUG", details={"slack_configured": bool(webhook)})
            last_beat = time.time()
        if args.once:
            break
        for _ in range(int(args.interval * 10)):
            if not RUNNING:
                break
            time.sleep(0.1)
    log.log("dispatcher_stopped")


if __name__ == "__main__":
    main()

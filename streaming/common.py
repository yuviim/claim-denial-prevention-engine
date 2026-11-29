"""Shared helpers for the Claims Shield streaming services (simulator + processor)."""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pyexasol

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "federation"))
from vm import vm_ip  # noqa: E402

CRED = Path.home() / ".exasol-starter-kit/credentials"
LOG_DIR = ROOT / "streaming" / "logs"
TOPIC_IN, TOPIC_SCORED, TOPIC_ALERTS, TOPIC_DLQ = "claims.submitted", "claims.scored", "claims.alerts", "claims.dlq"


def bootstrap() -> str:
    return os.getenv("KAFKA_BOOTSTRAP") or f"{vm_ip()}:9092"


def _connect(user, pw_file, autocommit):
    return pyexasol.connect(dsn=os.getenv("EXA_DSN", "127.0.0.1:8563"), user=user,
                            password=(CRED / pw_file).read_text().strip(), encryption=True,
                            websocket_sslopt={"cert_reqs": 0}, autocommit=autocommit, compression=True)


CONNECTION_LOST = (pyexasol.ExaRuntimeError, pyexasol.ExaCommunicationError, pyexasol.ExaConnectionError)


class ReconnectingConnection:
    """
    pyexasol connection that survives a database restart / dropped session (long-running services).
    * autocommit: a statement that fails because the connection is gone is replayed once on a fresh session
    * transactional (autocommit=False): reconnects and re-raises - the caller decides whether to retry the
      whole unit of work (a half-done transaction must never be silently replayed statement by statement)
    """

    def __init__(self, user, pw_file, autocommit):
        self._args = (user, pw_file, autocommit)
        self._conn = _connect(*self._args)
        self.reconnects = 0

    def reconnect(self):
        try:
            self._conn.close()
        except Exception:
            pass
        self._conn = _connect(*self._args)
        self.reconnects += 1

    def _lost(self, exc):
        return isinstance(exc, CONNECTION_LOST) or getattr(self._conn, "is_closed", False)

    def execute(self, *a, **kw):
        try:
            return self._conn.execute(*a, **kw)
        except Exception as exc:
            if not self._lost(exc):
                raise
            self.reconnect()
            if self._args[2]:                          # autocommit: safe to replay the single statement
                return self._conn.execute(*a, **kw)
            raise

    def rollback(self):
        try:
            self._conn.rollback()
        except Exception as exc:
            if not self._lost(exc):
                raise
            self.reconnect()                           # nothing to roll back on a dead session

    def __getattr__(self, name):                      # commit, format, close, ... delegate
        return getattr(self._conn, name)


def exasol(user="claims_shield_stream", pw_file="claims_shield_stream_password", autocommit=True):
    return ReconnectingConnection(user, pw_file, autocommit)


class ShieldLogger:
    """Structured logs to STARTER_KIT.SHIELD_LOG (via shield_log_event) and to streaming/logs/<service>.jsonl."""

    def __init__(self, service: str, conn=None):
        self.service = service
        self.conn = conn
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.file = (LOG_DIR / f"{service}.jsonl").open("a", buffering=1)

    def log(self, event, level="INFO", claim_id=None, actor=None, duration_ms=None, details=None, to_db=True):
        rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "service": self.service,
               "level": level, "event": event, "claim_id": claim_id, "duration_ms": duration_ms,
               "details": details or {}}
        self.file.write(json.dumps(rec, default=str) + "\n")
        print(f"{rec['ts']} {level:<5} {event} {json.dumps(details or {}, default=str)[:160]}", flush=True)
        if to_db and self.conn is not None:
            try:
                self.conn.execute(
                    "EXECUTE SCRIPT STARTER_KIT.shield_log_event({s}, {l}, {e}, {c}, {a}, {d}, NULL, NULL, NULL, {j})",
                    {"s": self.service, "l": level, "e": event, "c": claim_id or "", "a": actor or self.service,
                     "d": round(duration_ms, 1) if duration_ms is not None else None,
                     "j": json.dumps(details or {}, default=str)[:19000]})
            except Exception as exc:   # logging must never take the service down
                self.file.write(json.dumps({"ts": rec["ts"], "level": "ERROR", "event": "log_write_failed",
                                            "error": str(exc)[:300]}) + "\n")


class Timer:
    def __enter__(self):
        self.t = time.perf_counter()
        return self

    def __exit__(self, *a):
        self.ms = (time.perf_counter() - self.t) * 1000

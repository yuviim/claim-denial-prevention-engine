#!/usr/bin/env python3
"""
FirstPass — local import service (127.0.0.1:4911) for Integrations > Import data.

Runs as CLAIMS_SHIELD_IMPORTER (insert/update claims + remits only); the dashboard's DB user stays read-mostly.
File content arrives from the app over localhost with the shared token, is parsed and validated, and only the
mapped, minimum-necessary fields are written. Files are not stored; only their SHA-256 (duplicate guard).

  POST /import/preview  {filename, content_b64, target?: claims|remits, mapping?: {field: column}}
        -> {token, kind, stats, errors[], warnings[], sample[], csv?: {headers, mapping, fields}}
  POST /import/load     {token, mode: PENDING|SUBMITTED, actor} -> {batch_id, inserted, updated, denials, skipped}
Header: X-FirstPass-Token: <~/.exasol-starter-kit/credentials/integration_service_token>

    .venv/bin/python ingest/ingest_service.py
"""
from __future__ import annotations

import base64
import hmac
import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pyexasol

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "streaming"))
import loader as L  # noqa: E402
from common import ShieldLogger  # noqa: E402
from x12 import X12Error, parse  # noqa: E402

CRED = Path.home() / ".exasol-starter-kit/credentials"
TOKEN = (CRED / "integration_service_token").read_text().strip()
PORT = 4911
MAX_BYTES = 25 * 1024 * 1024
PREVIEWS: dict = {}           # token -> prepared load (expires)
LOCK = threading.Lock()


class BadRequest(Exception):
    pass


def exa(autocommit=True):
    return pyexasol.connect(dsn="127.0.0.1:8563", user="claims_shield_importer",
                            password=(CRED / "claims_shield_importer_password").read_text().strip(),
                            encryption=True, websocket_sslopt={"cert_reqs": 0}, autocommit=autocommit)


def _fmt(items, limit=200):
    return [{"where": w, "message": m} for w, m in items[:limit]]


def _sample_claims(rows, n=8):
    return [{k: (str(v) if v is not None else None) for k, v in r.items()
             if k in ("claim_id", "source_ref", "line_no", "patient_id", "payer_id", "cpt_code", "modifier",
                      "icd10_code", "units", "amount", "service_date", "prior_auth_number")} for r in rows[:n]]


def _sample_remits(updates, n=8):
    return [{"claim_id": u["claim_id"], "source_ref": u["source_ref"], "line_no": u["line_no"], "status": u["status"],
             "paid": u["paid"], "carc": (u["denial"] or {}).get("carc"), "rarc": (u["denial"] or {}).get("rarc"),
             "adjudication_date": str(u["adjudication_date"])} for u in updates[:n]]


def preview(b):
    name = str(b.get("filename") or "upload")[:255]
    try:
        data = base64.b64decode(b.get("content_b64") or "", validate=True)
    except Exception:
        raise BadRequest("File content is not valid base64")
    if not data:
        raise BadRequest("The file is empty")
    if len(data) > MAX_BYTES:
        raise BadRequest(f"File larger than {MAX_BYTES // 1024 // 1024} MB: split it or use a scheduled S3/SFTP load")
    digest = L.sha256(data)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    conn = exa()
    try:
        ref = L.Reference(conn)
        result = {"filename": name, "sha256": digest, "already_loaded": ref.known_hashes.get(digest)}
        if text.lstrip("﻿ \r\n\t").startswith("ISA"):
            try:
                x = parse(text)
            except X12Error as e:
                raise BadRequest(f"X12: {e}")
            if x.kind == "837P":
                rows, errs, warns, skipped = L.map_claims(x.claims, ref, "837P")
                kind, prep = "837P", {"type": "claims", "rows": rows}
                stats = {"claims": len(x.claims), "lines": sum(len(c["lines"]) for c in x.claims),
                         "valid": len(rows), "invalid": len(errs), "already_imported": skipped}
                sample = _sample_claims(rows)
            else:
                updates, errs, warns, skipped = L.map_remits(x.payments, x.payment_info, ref, conn)
                kind, prep = "835", {"type": "remits", "updates": updates}
                pi = x.payment_info
                stats = {"claim_payments": len(x.payments), "lines_matched": len(updates),
                         "denied_lines": sum(1 for u in updates if u["denial"]), "invalid": len(errs),
                         "skipped": skipped, "payment_amount": pi.get("payment_amount"),
                         "payment_date": str(pi.get("payment_date") or ""), "check_number": pi.get("check_number"),
                         "payer": pi.get("payer_name")}
                sample = _sample_remits(updates)
            errs = [(f"segment {w}" if isinstance(w, int) else w, m) for w, m in x.errors] + errs
            warns = [(f"segment {w}" if isinstance(w, int) else w, m) for w, m in x.warnings] + warns
            csv_info = None
        else:
            if name.lower().endswith((".x12", ".edi", ".837", ".835")):
                raise BadRequest("The file has an X12 extension but does not start with an ISA segment")
            headers, rows_raw = L.csv_headers_and_rows(text)
            if len(headers) < 2 or not rows_raw:
                raise BadRequest("Not an X12 file, and not a CSV with a header row and at least one data row")
            target = b.get("target") or L.guess_csv_target(headers)
            fields = L.CLAIM_FIELDS if target == "claims" else L.REMIT_FIELDS
            mapping = b.get("mapping") or L.suggest_mapping(headers, fields)
            missing = [f for f, (req, _) in fields.items() if req and not mapping.get(f)]
            csv_info = {"headers": headers, "target": target, "mapping": mapping, "missing": missing,
                        "fields": [{"field": f, "required": req} for f, (req, _) in fields.items()]}
            if missing:
                return dict(result, kind="CSV", needs_mapping=True, csv=csv_info,
                            stats={"rows": len(rows_raw)}, errors=[], warnings=[], sample=[])
            if target == "claims":
                claims = L.csv_to_claims(headers, rows_raw, mapping)
                rows, errs, warns, skipped = L.map_claims(claims, ref, "CSV")
                kind, prep = "CSV_CLAIMS", {"type": "claims", "rows": rows}
                stats = {"rows": len(rows_raw), "claims": len(claims), "valid": len(rows), "invalid": len(errs),
                         "already_imported": skipped}
                sample = _sample_claims(rows)
            else:
                payments, info = L.csv_to_remits(headers, rows_raw, mapping)
                updates, errs, warns, skipped = L.map_remits(payments, info, ref, conn)
                kind, prep = "CSV_REMITS", {"type": "remits", "updates": updates}
                stats = {"rows": len(rows_raw), "lines_matched": len(updates),
                         "denied_lines": sum(1 for u in updates if u["denial"]), "invalid": len(errs),
                         "skipped": skipped}
                sample = _sample_remits(updates)
        token = uuid.uuid4().hex
        with LOCK:
            now = time.time()
            for k in [k for k, v in PREVIEWS.items() if v["expires"] < now]:
                PREVIEWS.pop(k, None)
            PREVIEWS[token] = {"expires": now + 1800, "kind": kind, "filename": name, "sha256": digest,
                               "prep": prep, "warnings": len(warns), "records_in": stats.get("lines")
                               or stats.get("claim_payments") or stats.get("rows") or 0}
        return dict(result, token=token, kind=kind, stats=stats, errors=_fmt(errs), warnings=_fmt(warns),
                    sample=sample, csv=csv_info, loadable=bool(prep.get("rows") or prep.get("updates")))
    finally:
        conn.close()


def load(b):
    token, mode, actor = b.get("token"), str(b.get("mode") or "PENDING").upper(), str(b.get("actor") or "unknown")[:60]
    if mode not in ("PENDING", "SUBMITTED"):
        raise BadRequest("mode must be PENDING or SUBMITTED")
    with LOCK:
        p = PREVIEWS.pop(token, None)
    if not p:
        raise BadRequest("Preview expired or already loaded: upload the file again")
    t0 = time.perf_counter()
    conn = exa(autocommit=False)
    log_conn = exa()
    try:
        ref = L.Reference(conn)
        if p["sha256"] in ref.known_hashes:
            raise BadRequest(f"This exact file was already loaded (batch {ref.known_hashes[p['sha256']]})")
        batch_id = L.new_batch_id(p["kind"])
        inserted = updated = denials = 0
        if p["prep"]["type"] == "claims":
            inserted = L.load_claims(conn, batch_id, p["prep"]["rows"], mode)
        else:
            updated, denials = L.load_remits(conn, batch_id, p["prep"]["updates"], ref)
        n_valid = inserted or updated
        ms = (time.perf_counter() - t0) * 1000
        conn.execute("""INSERT INTO STARTER_KIT.IMPORT_BATCHES (batch_id, file_name, file_type, file_sha256, load_mode,
                        records_in, inserted, updated, skipped, denials, warnings, loaded_by, duration_ms)
                        VALUES ({b}, {f}, {k}, {h}, {m}, {n}, {i}, {u}, {s}, {d}, {w}, {a}, {ms})""",
                     {"b": batch_id, "f": p["filename"], "k": p["kind"], "h": p["sha256"],
                      "m": mode if p["prep"]["type"] == "claims" else None, "n": p["records_in"], "i": inserted,
                      "u": updated, "s": max(p["records_in"] - n_valid, 0), "d": denials, "w": p["warnings"],
                      "a": actor, "ms": ms})
        conn.commit()
        ShieldLogger("import-service", log_conn).log("file_loaded", actor=actor, duration_ms=ms, details={
            "batch_id": batch_id, "file_type": p["kind"], "inserted": inserted, "updated": updated, "denials": denials})
        return {"batch_id": batch_id, "kind": p["kind"], "inserted": inserted, "updated": updated, "denials": denials,
                "ms": round(ms)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
        log_conn.close()


ROUTES = {"/import/preview": preview, "/import/load": load}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        data = json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"status": "ok"}) if self.path == "/health" else self._send(404, {"error": "not found"})

    def do_POST(self):
        if not hmac.compare_digest(self.headers.get("X-FirstPass-Token", ""), TOKEN):
            return self._send(401, {"error": "unauthorized"})
        op = ROUTES.get(self.path)
        if not op:
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n > MAX_BYTES * 1.4 + 10000:
                raise BadRequest("request too large")
            self._send(200, op(json.loads(self.rfile.read(n) or b"{}")))
        except BadRequest as e:
            self._send(400, {"error": str(e)})
        except pyexasol.ExaError as e:
            msg = str(e).split("message     =>")[-1].split("(Session")[0].strip()[:300]
            self._send(500, {"error": f"Database error: {msg}"})
        except Exception as e:                      # never echo file content
            self._send(500, {"error": f"{type(e).__name__}: {str(e)[:200]}"})

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))


def main():
    print(f"FirstPass import service on http://127.0.0.1:{PORT} (user CLAIMS_SHIELD_IMPORTER)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

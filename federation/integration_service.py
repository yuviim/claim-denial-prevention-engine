#!/usr/bin/env python3
"""
FirstPass — local integration service (127.0.0.1:4910): self-service data sources for Integrations > Add data source.

Why a separate service: creating CONNECTIONs and views needs privileges the dashboard's DB user must not have.
This service runs as CLAIMS_SHIELD_INTEGRATOR; the app only knows its URL and a shared token (env var).
Passwords submitted here go straight into an Exasol CONNECTION (stored encrypted by Exasol) and are never
logged, echoed or written to any table.

  GET  /health
  POST /sources/connect  {name, display_name, type: postgresql, host, port, database, user, password, actor}
                         -> creates CONNECTION FED_<NAME>, discovers tables, registers source (CONNECTED)
  POST /sources/tables   {name}                              -> re-discover tables of a registered source
  POST /sources/expose   {name, tables: [{schema, table, ask_visible}], actor}
                         -> one live view per table FEDERATED.<NAME>__<TABLE>, grants app (+ Ask if ask_visible)
  POST /sources/remove   {name, actor}                       -> drops views + connection, marks REMOVED
Every request needs header  X-FirstPass-Token: <~/.exasol-starter-kit/credentials/integration_service_token>

    .venv/bin/python federation/integration_service.py
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pyexasol

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "streaming"))
from common import ShieldLogger  # noqa: E402

CRED = Path.home() / ".exasol-starter-kit/credentials"
TOKEN = (CRED / "integration_service_token").read_text().strip()
PORT = 4910
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,29}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9\-.]*[A-Za-z0-9])?$")
DB_RE = re.compile(r"^[A-Za-z0-9_\-]{1,63}$")
LOCK = threading.Lock()          # one DDL operation at a time


class BadRequest(Exception):
    pass


def exa():
    return pyexasol.connect(dsn="127.0.0.1:8563", user="claims_shield_integrator",
                            password=(CRED / "claims_shield_integrator_password").read_text().strip(),
                            encryption=True, websocket_sslopt={"cert_reqs": 0}, autocommit=True)


def ident(s: str) -> str:
    """Exasol identifier from a source name (uppercase, [A-Z0-9_], starts with a letter)."""
    out = re.sub(r"[^A-Za-z0-9_]", "_", s).upper().strip("_") or "T"
    return out if out[0].isalpha() else "T_" + out


def exa_type(data_type, char_len, prec, scale):
    t = (data_type or "").lower()
    if t in ("smallint", "integer", "bigint"):
        return "DECIMAL(19,0)"
    if t in ("numeric", "decimal"):
        if prec and int(prec) <= 36:
            return f"DECIMAL({int(prec)},{int(scale or 0)})"
        return "DOUBLE"
    if t in ("real", "double precision"):
        return "DOUBLE"
    if t == "boolean":
        return "BOOLEAN"
    if t == "date":
        return "DATE"
    if t.startswith("timestamp"):
        return "TIMESTAMP"
    if t in ("character varying", "character", "varchar", "char"):
        return f"VARCHAR({min(int(char_len or 2000), 2000000)})"
    if t in ("json", "jsonb", "text", "xml"):
        return "VARCHAR(2000000)"
    if t == "uuid":
        return "VARCHAR(36)"
    return "VARCHAR(2000)"          # anything else is emitted as text


def validate_connect(b):
    name = str(b.get("name", ""))
    if not NAME_RE.match(name):
        raise BadRequest("Name: 2-30 characters, letters/digits/underscore, starting with a letter")
    if b.get("type") != "postgresql":
        raise BadRequest("Only PostgreSQL can be connected live on this Exasol edition")
    host = str(b.get("host", "")).strip()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not HOST_RE.match(host):
            raise BadRequest("Host must be a hostname or IP address")
    try:
        port = int(b.get("port", 5432))
        assert 1 <= port <= 65535
    except (ValueError, AssertionError):
        raise BadRequest("Port must be 1-65535")
    db = str(b.get("database", "")).strip()
    user = str(b.get("user", "")).strip()
    if not DB_RE.match(db) or not DB_RE.match(user):
        raise BadRequest("Database and user: letters, digits, '_' or '-' only")
    if not b.get("password"):
        raise BadRequest("Password is required")
    sslmode = str(b.get("sslmode") or "prefer")
    if sslmode not in ("disable", "prefer", "require", "verify-full"):
        raise BadRequest("SSL mode must be disable, prefer, require or verify-full")
    schema = str(b.get("schema") or "").strip()
    if schema and not DB_RE.match(schema):
        raise BadRequest("Schema filter: letters, digits, '_' or '-' only")
    return name.upper(), host, port, db, user, sslmode, schema


def discover(c, conn_name):
    rows = c.execute(f"SELECT FEDERATED.FED_DISCOVER('{conn_name}')").fetchall()
    tables = {}
    for schema, table, col, dtype, clen, prec, scale, ordinal, est in rows:
        t = tables.setdefault((schema, table), {"schema": schema, "table": table, "columns": [],
                                                 "est_rows": int(est or 0)})
        t["columns"].append({"name": col, "type": dtype, "exa_type": exa_type(dtype, clen, prec, scale)})
    return list(tables.values())


def clean_error(e: Exception) -> str:
    """Turn database / driver errors into one actionable sentence (never echoes credentials)."""
    s = str(e)
    if "password authentication failed" in s:
        return "Login failed: wrong user or password"
    if "could not translate host name" in s or "Name or service not known" in s:
        return "Host not found (use the address as seen from the Exasol database)"
    if "SSL" in s and ("not support" in s or "SSL off" in s or "no encryption" in s):
        return "The server does not accept SSL: choose SSL mode 'disable' or 'prefer', or enable TLS on the server"
    if "does not exist" in s and "database" in s:
        return "Database does not exist on that server"
    if "timeout expired" in s or "Connection refused" in s or "No route to host" in s or "connection failed" in s:
        return "Cannot reach a PostgreSQL server at that host/port from the Exasol database"
    if "permission denied" in s:
        return "Connected, but the user lacks permission to read the catalog / tables"
    m = re.search(r"psycopg\.\w+: (.+)", s)
    if m:
        return m.group(1).strip()[:300]
    m = re.search(r"message\s+=>\s+(.*?)\(Session", s, re.S)
    return (m.group(1) if m else s).strip()[:300]


def op_connect(b):
    name, host, port, db, user, sslmode, schema = validate_connect(b)
    query = f"?sslmode={sslmode}" + (f"&schema={schema}" if schema else "")
    conn_name = f"FED_{name}"
    actor = str(b.get("actor", "unknown"))[:60]
    display = str(b.get("display_name") or name.title())[:100]
    with LOCK:
        c = exa()
        try:
            if c.execute("SELECT COUNT(*) FROM FEDERATED.DATA_SOURCES WHERE source_name = {n} AND source_status <> 'REMOVED'",
                         {"n": name}).fetchval():
                raise BadRequest(f"A source named {name} already exists - remove it first or pick another name")
            c.execute(f"CREATE OR REPLACE CONNECTION {conn_name} TO {{a}} USER {{u}} IDENTIFIED BY {{p}}",
                      {"a": f"postgresql://{host}:{port}/{db}{query}", "u": user, "p": b["password"]})
            c.execute(f"GRANT ACCESS ON CONNECTION {conn_name} TO CLAIMS_SHIELD_INTEGRATOR")
            try:
                tables = discover(c, conn_name)
            except Exception as e:
                c.execute(f"DROP CONNECTION IF EXISTS {conn_name}")
                raise BadRequest(clean_error(e))
            c.execute("DELETE FROM FEDERATED.DATA_SOURCES WHERE source_name = {n}", {"n": name})
            c.execute("""INSERT INTO FEDERATED.DATA_SOURCES (source_name, source_type, display_name, host, port,
                         database_name, username, connection_name, source_status, created_by)
                         VALUES ({n}, 'postgresql', {d}, {h}, {p}, {db}, {u}, {cn}, 'CONNECTED', {a})""",
                      {"n": name, "d": display, "h": host, "p": port, "db": db, "u": user, "cn": conn_name, "a": actor})
            ShieldLogger("integration-service", c).log("source_connected", actor=actor, details={
                "source": name, "host": host, "port": port, "database": db, "sslmode": sslmode,
                "schema_filter": schema or None, "tables_found": len(tables)})
            return {"name": name, "tables": tables}
        finally:
            c.close()


def op_tables(b):
    name = str(b.get("name", "")).upper()
    c = exa()
    try:
        cn = c.execute("SELECT connection_name FROM FEDERATED.DATA_SOURCES WHERE source_name = {n} "
                       "AND source_status <> 'REMOVED'", {"n": name}).fetchval()
        if not cn:
            raise BadRequest("Unknown source")
        return {"name": name, "tables": discover(c, cn)}
    finally:
        c.close()


def op_expose(b):
    name = str(b.get("name", "")).upper()
    actor = str(b.get("actor", "unknown"))[:60]
    want = b.get("tables") or []
    if not want:
        raise BadRequest("Select at least one table")
    with LOCK:
        c = exa()
        try:
            cn = c.execute("SELECT connection_name FROM FEDERATED.DATA_SOURCES WHERE source_name = {n} "
                           "AND source_status <> 'REMOVED'", {"n": name}).fetchval()
            if not cn:
                raise BadRequest("Unknown source")
            found = {(t["schema"], t["table"]): t for t in discover(c, cn)}
            done = []
            for w in want:
                t = found.get((w.get("schema"), w.get("table")))
                if not t:
                    raise BadRequest(f"Table {w.get('schema')}.{w.get('table')} not found on the source")
                view = f"{name}__{ident(t['table'])}"[:128]
                cols, seen = [], set()
                for col in t["columns"]:
                    cid = ident(col["name"])
                    while cid in seen:
                        cid += "_"
                    seen.add(cid)
                    cols.append((col["name"], cid, col["exa_type"]))
                src_cols = json.dumps([x[0] for x in cols]).replace("'", "''")
                emits = ", ".join(f'"{cid}" {typ}' for _, cid, typ in cols)
                c.execute(f"""CREATE OR REPLACE VIEW FEDERATED."{view}" AS
                    SELECT FEDERATED.FED_FETCH('{cn}', '{t['schema'].replace("'", "''")}',
                                               '{t['table'].replace("'", "''")}', '{src_cols}')
                    EMITS ({emits}) FROM (VALUES (1)) AS one(x)
                    COMMENT IS 'Federated live from {name} ({t['schema']}.{t['table']}) via FirstPass integrations'""")
                n = c.execute(f'SELECT COUNT(*) FROM FEDERATED."{view}"').fetchval()      # proves it works
                c.execute(f'GRANT SELECT ON FEDERATED."{view}" TO CLAIMS_SHIELD_APP')
                ask = bool(w.get("ask_visible"))
                if ask:
                    c.execute(f'GRANT SELECT ON FEDERATED."{view}" TO CLAIMS_SHIELD_ASK')
                else:
                    try:
                        c.execute(f'REVOKE SELECT ON FEDERATED."{view}" FROM CLAIMS_SHIELD_ASK')
                    except pyexasol.ExaQueryError:
                        pass
                c.execute("DELETE FROM FEDERATED.SOURCE_TABLES WHERE source_name = {n} AND src_schema = {s} "
                          "AND src_table = {t}", {"n": name, "s": t["schema"], "t": t["table"]})
                c.execute("""INSERT INTO FEDERATED.SOURCE_TABLES (source_name, src_schema, src_table, view_name,
                             column_count, est_rows, ask_visible, exposed_by)
                             VALUES ({n}, {s}, {t}, {v}, {cc}, {r}, {a}, {by})""",
                          {"n": name, "s": t["schema"], "t": t["table"], "v": f"FEDERATED.{view}",
                           "cc": len(cols), "r": n, "a": ask, "by": actor})
                done.append({"view": f"FEDERATED.{view}", "rows": n, "columns": len(cols), "ask_visible": ask})
            c.execute("""UPDATE FEDERATED.DATA_SOURCES SET source_status = 'ACTIVE', updated_at = CURRENT_TIMESTAMP,
                         tables_exposed = (SELECT COUNT(*) FROM FEDERATED.SOURCE_TABLES WHERE source_name = {n}),
                         last_error = NULL WHERE source_name = {n}""", {"n": name})
            ShieldLogger("integration-service", c).log("tables_exposed", actor=actor, details={
                "source": name, "views": [d["view"] for d in done], "ask_visible": [d["ask_visible"] for d in done]})
            return {"name": name, "exposed": done}
        finally:
            c.close()


def op_remove(b):
    name = str(b.get("name", "")).upper()
    actor = str(b.get("actor", "unknown"))[:60]
    with LOCK:
        c = exa()
        try:
            row = c.execute("SELECT connection_name FROM FEDERATED.DATA_SOURCES WHERE source_name = {n}",
                            {"n": name}).fetchone()
            if not row:
                raise BadRequest("Unknown source")
            views = c.execute("SELECT view_name FROM FEDERATED.SOURCE_TABLES WHERE source_name = {n}",
                              {"n": name}).fetchcol()
            for v in views:
                schema, view = v.split(".", 1)
                c.execute(f'DROP VIEW IF EXISTS {schema}."{view}"')
            c.execute(f"DROP CONNECTION IF EXISTS {row[0]}")
            c.execute("DELETE FROM FEDERATED.SOURCE_TABLES WHERE source_name = {n}", {"n": name})
            c.execute("UPDATE FEDERATED.DATA_SOURCES SET source_status = 'REMOVED', tables_exposed = 0, "
                      "updated_at = CURRENT_TIMESTAMP WHERE source_name = {n}", {"n": name})
            ShieldLogger("integration-service", c).log("source_removed", actor=actor,
                                                         details={"source": name, "views_dropped": len(views)})
            return {"name": name, "views_dropped": len(views)}
        finally:
            c.close()


ROUTES = {"/sources/connect": op_connect, "/sources/tables": op_tables, "/sources/expose": op_expose,
          "/sources/remove": op_remove}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body):
        data = json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self):
        return hmac.compare_digest(self.headers.get("X-FirstPass-Token", ""), TOKEN)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        op = ROUTES.get(self.path)
        if not op:
            return self._send(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n > 1_000_000:
                raise BadRequest("request too large")
            body = json.loads(self.rfile.read(n) or b"{}")
            t0 = time.perf_counter()
            res = op(body)
            res["ms"] = round((time.perf_counter() - t0) * 1000)
            self._send(200, res)
        except BadRequest as e:
            self._send(400, {"error": str(e)})
        except Exception as e:                          # never echo request bodies (they may hold a password)
            self._send(500, {"error": clean_error(e)})

    def log_message(self, fmt, *args):               # access log without bodies
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"FirstPass integration service on http://127.0.0.1:{PORT} (user CLAIMS_SHIELD_INTEGRATOR)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

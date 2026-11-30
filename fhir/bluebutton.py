#!/usr/bin/env python3
"""
FirstPass — CMS Blue Button 2.0 (sandbox) connector: live Medicare claims (FHIR ExplanationOfBenefit) via OAuth.

Flow (per bluebutton.cms.gov docs): authorization code + PKCE (S256), confidential client, HTTP Basic at the token
endpoint. A browser window opens on the CMS sandbox login; YOU sign in as a synthetic test beneficiary
(e.g. BBUser00000) and approve. The connector receives the code on http://localhost:8765/bluebutton/callback,
exchanges it, pulls ExplanationOfBenefit + Coverage for that beneficiary and lands them in Exasol (FHIR schema).

Secrets: client id / secret are read from ~/.exasol-starter-kit/credentials/bluebutton_client_{id,secret} (600);
tokens are written to bluebutton_tokens.json (600). Nothing secret is printed. Sandbox data is synthetic.

    .venv/bin/python fhir/bluebutton.py connect          # opens the CMS login, then syncs
    .venv/bin/python fhir/bluebutton.py sync             # re-sync with the saved token (until it expires)
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx

CRED = Path.home() / ".exasol-starter-kit/credentials"
HOST = "https://sandbox.bluebutton.cms.gov"
AUTHORIZE, TOKEN, FHIR = f"{HOST}/v2/o/authorize/", f"{HOST}/v2/o/token/", f"{HOST}/v2/fhir"
REDIRECT = "http://localhost:8765/bluebutton/callback"
SCOPES = "patient/ExplanationOfBenefit.rs patient/Coverage.rs"
TOKENS = CRED / "bluebutton_tokens.json"
SAMPLE_DIR = Path(__file__).resolve().parent / "bluebutton_samples"


def _client():
    return ((CRED / "bluebutton_client_id").read_text().strip(), (CRED / "bluebutton_client_secret").read_text().strip())


def _save_tokens(tok):
    tok["obtained_at"] = time.time()
    if TOKENS.exists():
        TOKENS.unlink()
    fd = os.open(TOKENS, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(tok, f)


def authorize(timeout=600):
    """Open the CMS consent page, wait for the redirect, exchange the code. Returns the token response."""
    cid, secret = _client()
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    url = AUTHORIZE + "?" + urllib.parse.urlencode({
        "client_id": cid, "redirect_uri": REDIRECT, "response_type": "code", "state": state, "scope": SCOPES,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if urllib.parse.urlparse(self.path).path != "/bluebutton/callback":
                self.send_response(404); self.end_headers(); return
            if q.get("state", [""])[0] != state:
                result["error"] = "state mismatch (possible CSRF) - ignored"
            elif "error" in q:
                result["error"] = q["error"][0]
            else:
                result["code"] = q.get("code", [""])[0]
            ok = "code" in result
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(("<html><body style='font-family:system-ui;padding:40px'><h2>"
                              + ("FirstPass is connected to Blue Button. You can close this tab."
                                 if ok else "Authorization failed: " + result.get("error", "")) + "</h2></body></html>").encode())

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 8765), Callback)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    print("Opening the CMS Blue Button sandbox login in your browser ...", flush=True)
    # a fresh incognito window: no developer-dashboard or Medicare.gov session can interfere with the login
    if subprocess.run(["open", "-na", "Google Chrome", "--args", "--incognito", url], check=False).returncode != 0:
        subprocess.run(["open", url], check=False)
    t0 = time.time()
    while "code" not in result and "error" not in result and time.time() - t0 < timeout:
        time.sleep(0.5)
    srv.shutdown()
    if "code" not in result:
        raise SystemExit(f"authorization did not complete: {result.get('error', 'timed out')}")
    r = httpx.post(TOKEN, auth=(cid, secret), timeout=30, data={
        "grant_type": "authorization_code", "code": result["code"], "redirect_uri": REDIRECT,
        "code_verifier": verifier})
    if r.status_code != 200:
        raise SystemExit(f"token exchange failed: HTTP {r.status_code} {r.text[:200]}")
    tok = r.json()
    if not tok.get("patient"):
        raise SystemExit("CMS issued a token without a beneficiary ('patient'): the consent was probably given while "
                         "signed in as the developer account. Log out of sandbox.bluebutton.cms.gov, run connect again "
                         "and sign in as a synthetic beneficiary (BBUser00000 ... BBUser10000).")
    _save_tokens(tok)
    print(f"authorized: beneficiary {tok.get('patient')} | scopes: {tok.get('scope')} | "
          f"expires in {tok.get('expires_in')}s | refresh token: {'yes' if tok.get('refresh_token') else 'no'}")
    return tok


def _token():
    if not TOKENS.exists():
        raise SystemExit("not connected: run  fhir/bluebutton.py connect")
    tok = json.loads(TOKENS.read_text())
    if time.time() - tok["obtained_at"] > float(tok.get("expires_in", 3600)) - 60:
        if not tok.get("refresh_token"):
            raise SystemExit("token expired and no refresh token (1-hour app): run  fhir/bluebutton.py connect")
        cid, secret = _client()
        r = httpx.post(TOKEN, auth=(cid, secret), timeout=30,
                       data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        if r.status_code != 200:
            raise SystemExit(f"refresh failed: HTTP {r.status_code}: run  fhir/bluebutton.py connect")
        tok = dict(r.json(), patient=r.json().get("patient", tok.get("patient")))
        _save_tokens(tok)
    return tok


def fetch_all(path, params, tok):
    """GET a FHIR search, following Bundle next links. Returns resources."""
    out, url, first = [], f"{FHIR}/{path}", True
    with httpx.Client(timeout=60, headers={"Authorization": f"Bearer {tok['access_token']}",
                                           "Accept": "application/fhir+json"}) as h:
        while url:
            r = h.get(url, params=params if first else None)
            first = False
            if r.status_code != 200:
                raise SystemExit(f"GET {path}: HTTP {r.status_code} {r.text[:200]}")
            b = r.json()
            out += [e["resource"] for e in b.get("entry", []) if "resource" in e]
            url = next((l["url"] for l in b.get("link", []) if l.get("relation") == "next"), None)
    return out


def sync(save_sample=True):
    tok = _token()
    pid = tok.get("patient")
    t0 = time.perf_counter()
    eobs = fetch_all("ExplanationOfBenefit", {"patient": pid, "_count": 50}, tok)
    cov = fetch_all("Coverage", {"beneficiary": pid}, tok)
    ms = (time.perf_counter() - t0) * 1000
    print(f"fetched {len(eobs)} ExplanationOfBenefit and {len(cov)} Coverage resources in {ms / 1000:.1f}s")
    if save_sample:      # synthetic sandbox data: kept locally to build / verify the field mapping
        SAMPLE_DIR.mkdir(exist_ok=True)
        (SAMPLE_DIR / "eob_sample.json").write_text(json.dumps(eobs[:5], indent=1))
        types = {}
        for e in eobs:
            for c in e.get("type", {}).get("coding", []):
                if "eob-type" in c.get("system", "") or "claim-type" in c.get("system", ""):
                    types[c.get("code")] = types.get(c.get("code"), 0) + 1
        print("claim types:", types)
    return pid, eobs, cov, ms


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sync"
    if cmd == "connect":
        authorize()
        sync()
    elif cmd == "sync":
        sync()
    else:
        raise SystemExit(__doc__)

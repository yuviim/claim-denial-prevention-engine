#!/usr/bin/env python3
"""
Claims Shield — tests for the FHIR client's SMART Backend Services auth (the Epic server-to-server flow) and
search behaviour, against an in-process mock EHR (httpx.MockTransport). Uses a throwaway key pair; never touches
real credentials or the network.

    .venv/bin/python fhir/test_fhir_client.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fhir_client import FHIRClient, FHIRError, SmartBackendAuth  # noqa: E402

BASE, TOKEN_URL, CLIENT_ID = "https://ehr.example/fhir/R4", "https://ehr.example/oauth2/token", "client-123"
passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed, failed = (passed + 1, failed) if cond else (passed, failed + 1)
    print(f"  {'PASS' if cond else 'FAIL'} {name} {'' if cond else detail}")


class MockEHR:
    def __init__(self, public_key):
        self.public_key, self.tokens_issued, self.assertions = public_key, 0, []
        self.revoke_next, self.throttle_next = False, 0
        self.valid = set()

    def __call__(self, req: httpx.Request) -> httpx.Response:
        if str(req.url) == TOKEN_URL:
            form = parse_qs(req.content.decode())
            assert form["grant_type"] == ["client_credentials"]
            assert form["client_assertion_type"] == ["urn:ietf:params:oauth:client-assertion-type:jwt-bearer"]
            a = form["client_assertion"][0]
            self.assertions.append(a)
            try:
                jwt.decode(a, self.public_key, algorithms=["RS384"], audience=TOKEN_URL, issuer=CLIENT_ID)
            except jwt.PyJWTError as e:
                return httpx.Response(400, json={"error": "invalid_client", "detail": str(e)})
            self.tokens_issued += 1
            tok = f"tok-{self.tokens_issued}"
            self.valid.add(tok)
            return httpx.Response(200, json={"access_token": tok, "token_type": "bearer", "expires_in": 3600})
        auth = req.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in self.valid:
            return httpx.Response(401, json={"resourceType": "OperationOutcome"})
        if self.revoke_next:
            self.revoke_next = False
            self.valid.discard(auth[7:])
            return httpx.Response(401, json={"resourceType": "OperationOutcome"})
        if self.throttle_next:
            self.throttle_next -= 1
            return httpx.Response(429)
        page = int(req.url.params.get("page", "1"))
        entries = [{"resource": {"resourceType": "Coverage", "id": f"c{page}-{i}"}, "search": {"mode": "match"}}
                   for i in range(2)]
        if page == 1:
            entries.append({"resource": {"resourceType": "Organization", "id": "o1"}, "search": {"mode": "include"}})
        links = [{"relation": "next", "url": f"{BASE}/Coverage?patient=p1&page={page + 1}"}] if page < 3 else []
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "searchset", "entry": entries, "link": links})


def main():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    ehr = MockEHR(key.public_key())
    auth = SmartBackendAuth(token_url=TOKEN_URL, client_id=CLIENT_ID, private_key_pem=pem, kid="claims-shield-1")
    client = FHIRClient(BASE, auth)
    client.http = httpx.Client(transport=httpx.MockTransport(ehr))
    time.sleep = lambda s: None          # no real backoff waits in tests

    print("SMART Backend Services auth")
    a = auth.client_assertion()
    hdr, claims = jwt.get_unverified_header(a), jwt.decode(a, options={"verify_signature": False})
    check("JWT signed RS384 with kid header", hdr.get("alg") == "RS384" and hdr.get("kid") == "claims-shield-1", hdr)
    check("iss = sub = client_id, aud = token endpoint",
          claims["iss"] == claims["sub"] == CLIENT_ID and claims["aud"] == TOKEN_URL, claims)
    check("short-lived (exp <= 5 min) with unique jti", 0 < claims["exp"] - claims["iat"] <= 300 and len(claims["jti"]) >= 16)
    check("unique jti per assertion (replay protection)",
          jwt.decode(auth.client_assertion(), options={"verify_signature": False})["jti"] != claims["jti"])

    print("search + token lifecycle")
    got = [r["id"] for r in client.search("Coverage", {"patient": "p1"})]
    check("follows paging across 3 pages", got == ["c1-0", "c1-1", "c2-0", "c2-1", "c3-0", "c3-1"], got)
    check("_include entries are not returned as matches", all(g.startswith("c") for g in got))
    check("one token reused for all pages", ehr.tokens_issued == 1, ehr.tokens_issued)
    check("token endpoint verified our signature", len(ehr.assertions) == 1)
    ehr.revoke_next = True
    list(client.search("Coverage", {"patient": "p1"}))
    check("401 -> refreshes token once and continues", ehr.tokens_issued == 2, ehr.tokens_issued)
    ehr.throttle_next = 2
    got = list(client.search("Coverage", {"patient": "p1"}))
    check("429 throttling -> retried, search completes", len(got) == 6, len(got))

    print("misconfiguration is reported, not swallowed")
    wrong = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    bad = FHIRClient(BASE, SmartBackendAuth(token_url=TOKEN_URL, client_id=CLIENT_ID, private_key_pem=wrong))
    bad.http = httpx.Client(transport=httpx.MockTransport(ehr))
    try:
        list(bad.search("Coverage", {"patient": "p1"}))
        check("wrong private key -> clear token error", False)
    except FHIRError as e:
        check("wrong private key -> clear token error", "token request failed: HTTP 400" in str(e), str(e)[:120])

    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

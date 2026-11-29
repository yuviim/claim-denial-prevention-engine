"""
Claims Shield — minimal FHIR R4 client with pluggable auth.

Auth modes
  none           open server (local HAPI demo)
  smart-backend  SMART Backend Services (system-to-system OAuth 2.0 client-credentials with a signed JWT client
                 assertion) - the method Epic, Oracle Health and most US EHRs use for server-to-server apps:
                   1. sign a JWT  {iss = sub = client_id, aud = token_url, jti = random, exp <= 5 min}
                      with the app's private key (RS384 by default; the public key/JWKS is registered with the EHR)
                   2. POST token_url  grant_type=client_credentials,
                      client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer, client_assertion
                   3. use the bearer access_token until shortly before it expires
Searches follow Bundle.link[next] (absolute URLs, as Epic returns them) and retry 429 / 5xx with backoff.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import jwt


class FHIRError(Exception):
    pass


@dataclass
class SmartBackendAuth:
    token_url: str
    client_id: str
    private_key_pem: bytes
    kid: str | None = None
    alg: str = "RS384"
    scope: str | None = None
    _token: str | None = field(default=None, repr=False)
    _expires: float = 0.0

    @classmethod
    def from_files(cls, token_url, client_id, private_key_path, **kw):
        return cls(token_url=token_url, client_id=client_id, private_key_pem=Path(private_key_path).read_bytes(), **kw)

    def client_assertion(self) -> str:
        now = int(time.time())
        claims = {"iss": self.client_id, "sub": self.client_id, "aud": self.token_url, "jti": uuid.uuid4().hex,
                  "iat": now, "nbf": now, "exp": now + 240}
        headers = {"kid": self.kid, "typ": "JWT"} if self.kid else {"typ": "JWT"}
        return jwt.encode(claims, self.private_key_pem, algorithm=self.alg, headers=headers)

    def header(self, http: httpx.Client) -> dict:
        if not self._token or time.time() > self._expires - 60:
            data = {"grant_type": "client_credentials",
                    "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
                    "client_assertion": self.client_assertion()}
            if self.scope:
                data["scope"] = self.scope
            r = http.post(self.token_url, data=data, timeout=30)
            if r.status_code != 200:
                raise FHIRError(f"token request failed: HTTP {r.status_code} {r.text[:300]}")
            body = r.json()
            self._token = body["access_token"]
            self._expires = time.time() + float(body.get("expires_in", 300))
        return {"Authorization": f"Bearer {self._token}"}


class FHIRClient:
    def __init__(self, base: str, auth: SmartBackendAuth | None = None, timeout: float = 60):
        self.base = base.rstrip("/")
        self.auth = auth
        self.http = httpx.Client(timeout=timeout, headers={"Accept": "application/fhir+json"})
        self.calls = 0

    def close(self):
        self.http.close()

    def _get(self, url, params=None):
        for attempt in range(5):
            headers = self.auth.header(self.http) if self.auth else {}
            self.calls += 1
            r = self.http.get(url, params=params, headers=headers)
            if r.status_code == 401 and self.auth and attempt == 0:
                self.auth._token = None          # token revoked/expired early: refresh once
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(min(2 ** attempt, 16))
                continue
            if r.status_code != 200:
                raise FHIRError(f"GET {url} -> HTTP {r.status_code}: {r.text[:300]}")
            return r.json()
        raise FHIRError(f"GET {url}: gave up after retries")

    def read(self, ref: str) -> dict:
        return self._get(f"{self.base}/{ref}")

    def search(self, resource_type: str, params: dict):
        """Yield every matching resource (search-mode 'match'), following paging links."""
        bundle = self._get(f"{self.base}/{resource_type}", params)
        while True:
            if bundle.get("resourceType") == "OperationOutcome":
                raise FHIRError(str(bundle.get("issue"))[:300])
            for e in bundle.get("entry", []):
                if e.get("search", {}).get("mode", "match") == "match" and "resource" in e:
                    yield e["resource"]
            nxt = next((l["url"] for l in bundle.get("link", []) if l.get("relation") == "next"), None)
            if not nxt:
                return
            bundle = self._get(nxt)

    def capability(self) -> dict:
        return self._get(f"{self.base}/metadata")

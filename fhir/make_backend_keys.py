#!/usr/bin/env python3
"""
Claims Shield — generate the key pair for a SMART Backend Services app (e.g. an Epic "Backend Systems" app).

  private key -> ~/.exasol-starter-kit/credentials/fhir_backend_private_key.pem   (mode 600, never leaves this Mac)
  public JWKS -> fhir/jwks.json                                                   (upload this to fhir.epic.com)

Refuses to overwrite an existing private key (rotating keys must be a deliberate act: use --rotate).

    .venv/bin/python fhir/make_backend_keys.py [--kid claims-shield-1] [--rotate]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

KEY = Path.home() / ".exasol-starter-kit/credentials/fhir_backend_private_key.pem"
JWKS = Path(__file__).resolve().parent / "jwks.json"


def b64u(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kid", default="claims-shield-1")
    ap.add_argument("--rotate", action="store_true")
    args = ap.parse_args()
    if KEY.exists() and not args.rotate:
        raise SystemExit(f"{KEY} exists; use --rotate to replace it (and re-upload the JWKS)")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption())
    KEY.parent.mkdir(parents=True, exist_ok=True)
    if KEY.exists():
        KEY.unlink()
    fd = os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    pub = key.public_key().public_numbers()
    JWKS.write_text(json.dumps({"keys": [{"kty": "RSA", "alg": "RS384", "use": "sig", "kid": args.kid,
                                          "n": b64u(pub.n), "e": b64u(pub.e)}]}, indent=2) + "\n")
    print(f"private key: {KEY} (600)\npublic JWKS: {JWKS}  <- upload to your EHR app registration (kid={args.kid})")


if __name__ == "__main__":
    main()

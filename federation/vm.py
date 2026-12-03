"""Helpers for reaching services inside the Exasol Personal VM from the Mac.

The VM's address (192.168.64.x) can change on every VM restart, so it is looked up through the launcher each time.
Inside the VM, Exasol always reaches the EHR Postgres at the podman gateway 10.88.0.1 (stable).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

DEPLOYMENT = os.getenv("EXASOL_DEPLOYMENT", "starter-kit-local")
CRED = Path.home() / ".exasol-starter-kit/credentials"


def ssh(cmd: str) -> str:
    """Run a command on the Exasol VM host. Exasol Personal 2.5 has no SSH key any more: go through the launcher."""
    return subprocess.run(["exakit", "exasol", "shell", "host", "-d", DEPLOYMENT, "--", "sh", "-c", cmd],
                          check=True, capture_output=True, text=True, timeout=120).stdout


def vm_ip() -> str:
    if os.getenv("EHR_PG_HOST"):
        return os.environ["EHR_PG_HOST"]
    m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", ssh("ip -4 addr show eth0"))
    if not m:
        raise RuntimeError("could not determine the Exasol VM IP")
    return m.group(1)


def pg_admin_params() -> dict:
    return dict(host=vm_ip(), port=5432, dbname="ehr", user="postgres", connect_timeout=10,
                password=(CRED / "ehr_postgres_admin_password").read_text().strip())

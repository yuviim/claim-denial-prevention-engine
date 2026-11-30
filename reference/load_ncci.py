#!/usr/bin/env python3
"""
FirstPass — load CMS NCCI Procedure-to-Procedure (PTP) edits (Medicare, practitioner) into Exasol.

The files contain CPT codes (AMA copyright). You download them yourself from
https://www.cms.gov/medicare/coding-billing/national-correct-coding-initiative-ncci-edits/medicare-ncci-procedure-procedure-ptp-edits
after accepting the AMA licence, into reference/ncci/ (git-ignored: never commit them). Loaded only into your
local database.

File layout (ccipra-vXXXrX-fN.zip -> .TXT, tab-delimited, CRLF, 6 header lines):
  Column 1 | Column 2 | * = in existence prior to 1996 | Effective (YYYYMMDD) | Deletion (YYYYMMDD or *) |
  Modifier indicator (0 not allowed, 1 allowed with NCCI-associated modifier, 9 not applicable) | Rationale

Only edits still active on/after --since (default 2024-01-01) are kept; the date range is enforced again at query time.

    .venv/bin/python reference/load_ncci.py [--since 2024-01-01]
"""
from __future__ import annotations

import argparse
import io
import re
import sys
import time
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect  # noqa: E402

DIR = ROOT / "reference/ncci"
CODE = re.compile(r"^[0-9A-Z]{5}$")


def ymd(s):
    s = (s or "").strip()
    return None if s in ("", "*") else date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def rows(path, since):
    with zipfile.ZipFile(path) as z:
        txt = [n for n in z.namelist() if n.upper().endswith(".TXT")]
        if not txt:
            raise SystemExit(f"{path.name}: no .TXT inside")
        with z.open(txt[0]) as f:
            for line in io.TextIOWrapper(f, encoding="latin-1", newline=""):
                p = line.rstrip("\r\n").split("\t")
                if len(p) < 6 or not CODE.match(p[0].strip()) or not CODE.match(p[1].strip()):
                    continue                                       # header / notes
                eff, dele, mod = ymd(p[3]), ymd(p[4]), p[5].strip()
                if eff is None or mod not in ("0", "1", "9") or (dele is not None and dele < since):
                    continue
                yield p[0].strip(), p[1].strip(), eff, dele, mod, (p[6].strip() if len(p) > 6 else "")[:120]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2024-01-01")
    since = date.fromisoformat(ap.parse_args().since)
    zips = sorted(DIR.glob("ccipra-*.zip"))
    if not zips:
        raise SystemExit(f"no ccipra-*.zip files in {DIR}")
    versions = {re.search(r"ccipra-(v\d+r\d+)", z.name).group(1) for z in zips}
    if len(versions) > 1:
        raise SystemExit(f"mixed NCCI versions {sorted(versions)}: keep one quarter's files only")
    version = versions.pop()
    parts = sorted(re.search(r"-f(\d)", z.name).group(1) for z in zips)
    c = connect()
    c.execute("""CREATE TABLE IF NOT EXISTS STARTER_KIT.NCCI_PTP_EDITS (
        column1_code VARCHAR(5) NOT NULL, column2_code VARCHAR(5) NOT NULL, effective_date DATE NOT NULL,
        deletion_date DATE, modifier_indicator CHAR(1) NOT NULL, rationale VARCHAR(120),
        ncci_version VARCHAR(10) NOT NULL, source_file VARCHAR(40) NOT NULL)""")
    c.execute("TRUNCATE TABLE STARTER_KIT.NCCI_PTP_EDITS")
    q = c.format.quote
    t0, total = time.perf_counter(), 0
    for z in zips:
        batch, n = [], 0
        for c1, c2, eff, dele, mod, why in rows(z, since):
            batch.append(f"({q(c1)},{q(c2)},DATE '{eff}',{'NULL' if dele is None else f'DATE {chr(39)}{dele}{chr(39)}'},"
                         f"{q(mod)},{q(why)},{q(version)},{q(z.name)})")
            if len(batch) == 10000:
                c.execute("INSERT INTO STARTER_KIT.NCCI_PTP_EDITS VALUES " + ",".join(batch))
                n += len(batch); batch = []
        if batch:
            c.execute("INSERT INTO STARTER_KIT.NCCI_PTP_EDITS VALUES " + ",".join(batch))
            n += len(batch)
        total += n
        print(f"{z.name}: {n:,} edits", flush=True)
    cols = {r[0]: r[1] for r in c.execute("""SELECT column_name, column_type FROM SYS.EXA_ALL_COLUMNS
                                             WHERE column_schema = 'STARTER_KIT' AND column_table = 'CLAIM_SCORES'""")}
    if "NCCI_EDIT" not in cols:
        c.execute("ALTER TABLE STARTER_KIT.CLAIM_SCORES ADD COLUMN ncci_edit VARCHAR(300)")
    if cols.get("OVERRIDE_REASON", "").startswith("VARCHAR(200)"):
        c.execute("ALTER TABLE STARTER_KIT.CLAIM_SCORES MODIFY COLUMN override_reason VARCHAR(600)")
    for reader in ("CLAIMS_SHIELD_APP", "CLAIMS_SHIELD_ASK"):
        c.execute(f"GRANT SELECT ON STARTER_KIT.NCCI_PTP_EDITS TO {reader}")
    s = c.execute("""SELECT COUNT(*), SUM(CASE WHEN modifier_indicator='0' THEN 1 ELSE 0 END),
                            SUM(CASE WHEN deletion_date IS NULL THEN 1 ELSE 0 END)
                     FROM STARTER_KIT.NCCI_PTP_EDITS""").fetchone()
    print(f"NCCI {version}: {total:,} edits loaded from part(s) {','.join(parts)} of 4 in "
          f"{time.perf_counter() - t0:.0f}s | modifier 0 (never together): {int(s[1]):,} | still active: {int(s[2]):,}")
    if parts != ["1", "2", "3", "4"]:
        print(f"WARNING: only part(s) {','.join(parts)} present; codes in the missing ranges are not checked yet")


if __name__ == "__main__":
    main()

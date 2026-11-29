#!/usr/bin/env python3
"""
FirstPass demo — a SECOND external source to add through Integrations > Add data source:
a payer-portal database (PostgreSQL, same container as the EHR) with synthetic

  portal.era_remittances   835 ERA lines: claim id, payer, paid / allowed / patient responsibility, CARC, check #
  portal.payer_contracts   contracted rate per payer x CPT, effective dates

Read-only login `portal_reader` (password in ~/.exasol-starter-kit/credentials/payer_portal_reader_password).
No patient identifiers: remittances reference claim ids only.

    .venv/bin/python federation/seed_payer_portal.py
"""
from __future__ import annotations

import os
import random
import secrets
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "federation"))
sys.path.insert(0, str(ROOT / "udfs"))
import vm  # noqa: E402
from shield_db import connect  # noqa: E402

PW = Path.home() / ".exasol-starter-kit/credentials/payer_portal_reader_password"


def main():
    if not PW.exists():
        fd = os.open(PW, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(18) + "\n")
    pw = PW.read_text().strip()
    exa = connect()
    adj = exa.execute("""SELECT c.claim_id, c.payer_id, c.cpt_code, c.amount, c.paid_amount, c.status,
                                c.adjudication_date, d.carc_code
                         FROM STARTER_KIT.CLAIMS c LEFT JOIN STARTER_KIT.DENIAL_HISTORY d ON d.claim_id = c.claim_id
                         WHERE c.status IN ('PAID', 'DENIED') AND c.adjudication_date >= ADD_DAYS(CURRENT_DATE, -400)""").fetchall()
    rules = exa.execute("SELECT DISTINCT payer_id, cpt_code FROM STARTER_KIT.PAYER_RULES").fetchall()
    rng = random.Random(7)
    admin = vm.pg_admin_params()
    with psycopg.connect(**admin, autocommit=True) as pg:
        if not pg.execute("SELECT 1 FROM pg_database WHERE datname = 'payer_portal'").fetchone():
            pg.execute("CREATE DATABASE payer_portal")
        if pg.execute("SELECT 1 FROM pg_roles WHERE rolname = 'portal_reader'").fetchone():
            pg.execute(psycopg.sql.SQL("ALTER ROLE portal_reader LOGIN PASSWORD {}").format(psycopg.sql.Literal(pw)))
        else:
            pg.execute(psycopg.sql.SQL("CREATE ROLE portal_reader LOGIN PASSWORD {}").format(psycopg.sql.Literal(pw)))
    with psycopg.connect(**dict(admin, dbname="payer_portal")) as pg:
        pg.execute("CREATE SCHEMA IF NOT EXISTS portal")
        pg.execute("DROP TABLE IF EXISTS portal.era_remittances, portal.payer_contracts")
        pg.execute("""CREATE TABLE portal.era_remittances (
            remit_id serial PRIMARY KEY, claim_id varchar(12) NOT NULL, payer_id varchar(20) NOT NULL,
            check_number varchar(20) NOT NULL, remit_date date NOT NULL, billed_amount numeric(12,2) NOT NULL,
            allowed_amount numeric(12,2) NOT NULL, paid_amount numeric(12,2) NOT NULL,
            patient_responsibility numeric(12,2) NOT NULL, claim_status_code varchar(2) NOT NULL,
            carc_code varchar(10))""")
        pg.execute("""CREATE TABLE portal.payer_contracts (
            payer_id varchar(20) NOT NULL, cpt_code varchar(5) NOT NULL, contracted_rate numeric(10,2) NOT NULL,
            effective_from date NOT NULL, effective_to date, PRIMARY KEY (payer_id, cpt_code, effective_from))""")
        rows = []
        for claim_id, payer, cpt, amount, paid, status, adj_date, carc in adj:
            amount = float(amount)
            allowed = round(amount * rng.uniform(0.55, 0.9), 2) if status == "PAID" else 0.0
            pr = round(allowed * rng.choice([0, 0, 0.1, 0.2]), 2)
            rows.append((claim_id, payer, f"CHK{rng.randint(10**7, 10**8 - 1)}", adj_date, amount, allowed,
                         round(allowed - pr, 2) if status == "PAID" else 0.0, pr, "1" if status == "PAID" else "4",
                         None if status == "PAID" else (carc or "CO-16")))
        with pg.cursor().copy("COPY portal.era_remittances (claim_id, payer_id, check_number, remit_date, billed_amount, "
                              "allowed_amount, paid_amount, patient_responsibility, claim_status_code, carc_code) "
                              "FROM STDIN") as cp:
            for r in rows:
                cp.write_row(r)
        for payer, cpt in rules:
            base = {"27447": 21000, "29881": 5200, "73721": 480, "99213": 92, "99214": 135, "99215": 190,
                    "36415": 9, "71046": 38, "80053": 14}.get(cpt, 100)
            pg.execute("INSERT INTO portal.payer_contracts VALUES (%s, %s, %s, '2025-01-01', NULL)",
                       (payer, cpt, round(base * rng.uniform(0.85, 1.25), 2)))
        pg.execute("GRANT CONNECT ON DATABASE payer_portal TO portal_reader")
        pg.execute("GRANT USAGE ON SCHEMA portal TO portal_reader")
        pg.execute("GRANT SELECT ON ALL TABLES IN SCHEMA portal TO portal_reader")
        pg.commit()
        n = pg.execute("SELECT COUNT(*) FROM portal.era_remittances").fetchone()[0]
        m = pg.execute("SELECT COUNT(*) FROM portal.payer_contracts").fetchone()[0]
    print(f"payer_portal: {n:,} ERA remittance lines, {m} contracted rates; login portal_reader "
          f"(password in {PW})")


if __name__ == "__main__":
    main()

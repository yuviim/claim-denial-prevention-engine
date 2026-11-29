#!/usr/bin/env python3
"""
Claims Shield — seed the local PostgreSQL "hospital EHR" (schema ehr) from the Exasol claims data,
so the two systems agree and federation produces real insights:

  ehr.patient_coverage     verified coverage (270/271) - the EHR's source of truth for eligibility
  ehr.prior_authorizations UM-system auth records. Seeded so that ~60% of pending claims flagged
                           "prior auth missing" in Exasol actually HAVE an approved auth in the EHR
                           that was never attached to the claim (a classic, fixable CO-197 cause).
  ehr.clinical_documents   signed op notes / imaging reports / progress notes per encounter, the
                           evidence a medical-necessity appeal needs.

Creates role exasol_reader (SELECT only on schema ehr) for the Exasol virtual schema.

    .venv/bin/python federation/seed_ehr.py
"""
from __future__ import annotations

import random
import sys
from datetime import date, timedelta
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "udfs"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from shield_db import connect  # noqa: E402
from vm import pg_admin_params  # noqa: E402

CRED = Path.home() / ".exasol-starter-kit/credentials"
PG = pg_admin_params()   # VM IP looked up over SSH (it can change on VM restart)
READER_PW = (CRED / "ehr_postgres_reader_password").read_text().strip()
rng = random.Random(7)

DDL = """
DROP SCHEMA IF EXISTS ehr CASCADE;
CREATE SCHEMA ehr;
CREATE TABLE ehr.patient_coverage (
    patient_id varchar(10) NOT NULL, payer_id varchar(20) NOT NULL, member_id varchar(20) NOT NULL,
    plan_type varchar(30) NOT NULL, effective_date date NOT NULL, term_date date,
    verified_at timestamp NOT NULL, verification_source varchar(20) NOT NULL,
    PRIMARY KEY (patient_id, payer_id, effective_date));
CREATE TABLE ehr.prior_authorizations (
    auth_number varchar(20) PRIMARY KEY, patient_id varchar(10) NOT NULL, payer_id varchar(20) NOT NULL,
    cpt_code varchar(5) NOT NULL, service_from date NOT NULL, service_to date NOT NULL,
    status varchar(10) NOT NULL, decision_date date, requested_by_npi varchar(10));
CREATE TABLE ehr.clinical_documents (
    doc_id bigserial PRIMARY KEY, patient_id varchar(10) NOT NULL, service_date date NOT NULL,
    doc_type varchar(30) NOT NULL, cpt_code varchar(5), signed boolean NOT NULL, signed_at timestamp,
    author_npi varchar(10));
CREATE INDEX ON ehr.prior_authorizations (patient_id, payer_id, cpt_code);
CREATE INDEX ON ehr.clinical_documents (patient_id, service_date);
COMMENT ON SCHEMA ehr IS 'Hospital EHR (synthetic). Federated into Exasol as virtual schema EHR.';
"""


def main():
    exa = connect()
    cov = exa.execute("""SELECT patient_id, payer_id, member_id, plan_type, effective_date, term_date
                         FROM STARTER_KIT.ELIGIBILITY""").fetchall()
    pa_claims = exa.execute("""
        SELECT f.claim_id, c.patient_id, f.payer_id, f.cpt_code, f.service_date, f.is_pa_missing, f.status,
               c.prior_auth_number, pv.npi
        FROM STARTER_KIT.CLAIM_FEATURES_V f
        JOIN STARTER_KIT.CLAIMS c ON c.claim_id = f.claim_id
        JOIN STARTER_KIT.PROVIDERS pv ON pv.provider_id = c.provider_id
        WHERE f.requires_prior_auth = 1""").fetchall()
    doc_claims = exa.execute("""
        SELECT c.patient_id, c.service_date, c.cpt_code, pv.npi, c.status
        FROM STARTER_KIT.CLAIMS c JOIN STARTER_KIT.PROVIDERS pv ON pv.provider_id = c.provider_id
        WHERE c.cpt_code IN ('27447', '29881', '73721', '99215')""").fetchall()
    exa.close()

    auths, linked_missing = [], 0
    for claim_id, pt, payer, cpt, dos, pa_missing, status, pa_no, npi in pa_claims:
        dos = date.fromisoformat(str(dos)[:10])   # pyexasol returns DATE as 'YYYY-MM-DD'
        if pa_no:   # auth on the claim -> the UM system has the matching approved record
            auths.append((pa_no, pt, payer, cpt, dos - timedelta(days=rng.randint(10, 40)),
                          dos + timedelta(days=rng.randint(30, 90)), "APPROVED",
                          dos - timedelta(days=rng.randint(5, 30)), npi))
        elif pa_missing and status == "PENDING" and rng.random() < 0.6:
            # approved in the UM system but never attached to the claim (fixable before submission)
            linked_missing += 1
            auths.append((f"UM{rng.randint(10**9, 10**10 - 1)}", pt, payer, cpt,
                          dos - timedelta(days=rng.randint(10, 40)), dos + timedelta(days=rng.randint(30, 90)),
                          "APPROVED", dos - timedelta(days=rng.randint(5, 30)), npi))
        elif pa_missing and rng.random() < 0.15:
            auths.append((f"UM{rng.randint(10**9, 10**10 - 1)}", pt, payer, cpt, dos - timedelta(days=20),
                          dos + timedelta(days=60), rng.choice(["PENDED", "DENIED"]), None, npi))
    seen, uniq = set(), []
    for a in auths:
        if a[0] not in seen:
            seen.add(a[0]); uniq.append(a)

    docs = []
    for pt, dos, cpt, npi, status in doc_claims:
        dos = date.fromisoformat(str(dos)[:10])
        types = {"27447": ["OP_NOTE", "IMAGING_REPORT", "PT_NOTES"], "29881": ["OP_NOTE", "IMAGING_REPORT"],
                 "73721": ["IMAGING_REPORT", "PROGRESS_NOTE"], "99215": ["PROGRESS_NOTE"]}[cpt]
        for t in types:
            if rng.random() < 0.8:
                signed = rng.random() < 0.9
                docs.append((pt, dos, t, cpt, signed,
                             (dos + timedelta(days=rng.randint(0, 3))) if signed else None, npi))

    with psycopg.connect(**PG, autocommit=True) as pg:
        pg.execute(DDL)
        with pg.cursor() as cur:
            with cur.copy("COPY ehr.patient_coverage FROM STDIN") as cp:
                for pt, payer, member, plan, eff, term in cov:
                    cp.write_row((pt, payer, member, plan, eff, term,
                                  f"{eff} 08:00:00", rng.choice(["270/271", "PORTAL", "ADT"])))
            with cur.copy("COPY ehr.prior_authorizations FROM STDIN") as cp:
                for a in uniq:
                    cp.write_row(a)
            with cur.copy("COPY ehr.clinical_documents (patient_id, service_date, doc_type, cpt_code, signed, "
                          "signed_at, author_npi) FROM STDIN") as cp:
                for d in docs:
                    cp.write_row(d)
        pg.execute("""DO $$ BEGIN
                        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'exasol_reader') THEN
                          CREATE ROLE exasol_reader LOGIN; END IF; END $$""")
        pg.execute(psycopg.sql.SQL("ALTER ROLE exasol_reader WITH LOGIN PASSWORD {}").format(
            psycopg.sql.Literal(READER_PW)))
        pg.execute("GRANT USAGE ON SCHEMA ehr TO exasol_reader")
        pg.execute("GRANT SELECT ON ALL TABLES IN SCHEMA ehr TO exasol_reader")
        for t in ("patient_coverage", "prior_authorizations", "clinical_documents"):
            n = pg.execute(f"SELECT COUNT(*) FROM ehr.{t}").fetchone()[0]
            print(f"  ehr.{t:<22} {n:>7,} rows")
    print(f"  pending claims with an approved EHR auth that is NOT on the claim: {linked_missing}")
    print("  role exasol_reader: SELECT on schema ehr")


if __name__ == "__main__":
    main()

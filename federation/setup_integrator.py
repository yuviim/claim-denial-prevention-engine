#!/usr/bin/env python3
"""
FirstPass — set up self-service data sources (Integrations > Add data source). Idempotent.

  CLAIMS_SHIELD_INTEGRATOR  the ONLY account that can create Exasol CONNECTIONs and federated views. Used by the
                            local integration service (federation/integration_service.py), never by the app.
                            Privileges: CREATE SESSION, CREATE CONNECTION, CREATE VIEW (only in schemas it owns),
                            owner of schema FEDERATED; it cannot read any FirstPass data.
  FEDERATED schema          FED_DISCOVER / FED_FETCH UDFs (owned by the integrator, so its views are grantable),
                            registry tables DATA_SOURCES / SOURCE_TABLES, and the user-exposed views.
  App + Ask users           SELECT on the registry; SELECT on each exposed view is granted per table by the service
                            (Ask only for tables marked safe / no PHI).

    .venv/bin/python federation/setup_integrator.py
"""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect, split_sql  # noqa: E402

CRED = Path.home() / ".exasol-starter-kit/credentials"
USER = "CLAIMS_SHIELD_INTEGRATOR"


def secret_file(name):
    p = CRED / name
    if not p.exists():
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(24) + "\n")
    return p.read_text().strip()


def main():
    c = connect()
    pw = secret_file("claims_shield_integrator_password")
    secret_file("integration_service_token")              # shared by the service and the Dash app (env var)
    if not c.execute("SELECT COUNT(*) FROM EXA_DBA_USERS WHERE USER_NAME = {u}", {"u": USER}).fetchval():
        c.execute(f'CREATE USER {USER} IDENTIFIED BY "{pw}"')
    for g in ("CREATE SESSION", "CREATE CONNECTION", "CREATE VIEW"):
        c.execute(f"GRANT {g} TO {USER}")
    c.execute("CREATE SCHEMA IF NOT EXISTS FEDERATED")
    c.execute(f"ALTER SCHEMA FEDERATED CHANGE OWNER {USER}")
    for st in split_sql((ROOT / "federation/sql/14_generic_federation.sql").read_text()):
        c.execute(st)
    c.execute("""CREATE TABLE IF NOT EXISTS FEDERATED.DATA_SOURCES (
        source_name      VARCHAR(40)   NOT NULL,
        source_type      VARCHAR(20)   NOT NULL,
        display_name     VARCHAR(100)  NOT NULL,
        host             VARCHAR(255)  NOT NULL,
        port             DECIMAL(5,0)  NOT NULL,
        database_name    VARCHAR(128)  NOT NULL,
        username         VARCHAR(128)  NOT NULL,
        connection_name  VARCHAR(128)  NOT NULL,
        source_status    VARCHAR(12)   NOT NULL,      -- CONNECTED | ACTIVE | FAILED | REMOVED
        tables_exposed   DECIMAL(5,0)  DEFAULT 0 NOT NULL,
        created_at       TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
        created_by       VARCHAR(60)   NOT NULL,
        updated_at       TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
        last_error       VARCHAR(1000),
        CONSTRAINT pk_data_sources PRIMARY KEY (source_name) ENABLE)""")
    c.execute("""CREATE TABLE IF NOT EXISTS FEDERATED.SOURCE_TABLES (
        source_name   VARCHAR(40)   NOT NULL,
        src_schema    VARCHAR(128)  NOT NULL,
        src_table     VARCHAR(128)  NOT NULL,
        view_name     VARCHAR(128)  NOT NULL,
        column_count  DECIMAL(5,0)  NOT NULL,
        est_rows      DECIMAL(18,0),
        ask_visible   BOOLEAN       NOT NULL,       -- FALSE = may contain PHI: never granted to Ask
        exposed_at    TIMESTAMP     DEFAULT CURRENT_TIMESTAMP NOT NULL,
        exposed_by    VARCHAR(60)   NOT NULL,
        CONSTRAINT pk_source_tables PRIMARY KEY (source_name, src_schema, src_table) ENABLE)""")
    # integrator may log its actions; app + Ask can read the registry (no secrets in it)
    c.execute(f"GRANT EXECUTE ON STARTER_KIT.SHIELD_LOG_EVENT TO {USER}")
    c.execute(f"GRANT INSERT ON STARTER_KIT.SHIELD_LOG TO {USER}")
    for reader in ("CLAIMS_SHIELD_APP", "CLAIMS_SHIELD_ASK"):
        for t in ("DATA_SOURCES", "SOURCE_TABLES"):
            c.execute(f"GRANT SELECT ON FEDERATED.{t} TO {reader}")
    print(f"ok: {USER} (CREATE CONNECTION/VIEW, owns FEDERATED), registry tables, UDFs FED_DISCOVER/FED_FETCH")


if __name__ == "__main__":
    main()

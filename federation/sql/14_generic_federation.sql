-- =====================================================================================
-- FirstPass — generic federation for user-added data sources (Integrations > Add data source)
--
-- FED_DISCOVER(conn)                    lists tables/columns of a PostgreSQL source (information_schema)
-- FED_FETCH(conn, schema, table, cols)  streams one table; the calling view declares EMITS(...) from the
--                                       discovered columns. Identifiers are quoted with psycopg.sql, so a
--                                       table/column name can never inject SQL.
-- Credentials live only in the named Exasol CONNECTION (address postgresql://host:port/database).
-- Exasol Personal nano cannot run IMPORT FROM JDBC (ETL-1100), so PostgreSQL goes through PYSHIELD
-- (psycopg); other engines use the JDBC virtual-schema SQL the UI generates for full Exasol editions.
-- =====================================================================================
-- schema FEDERATED is owned by CLAIMS_SHIELD_INTEGRATOR, so its views over these UDFs are grantable
OPEN SCHEMA FEDERATED;

CREATE OR REPLACE PYSHIELD SCALAR SCRIPT FED_DISCOVER(conn_name VARCHAR(128))
EMITS (table_schema VARCHAR(128), table_name VARCHAR(128), column_name VARCHAR(128), data_type VARCHAR(64),
       char_len DECIMAL(10,0), num_precision DECIMAL(5,0), num_scale DECIMAL(5,0), ordinal DECIMAL(5,0),
       est_rows DECIMAL(18,0)) AS
import psycopg
from urllib.parse import parse_qs, urlparse


def _connect(name):
    c = exa.get_connection(name)
    u = urlparse(c.address)
    if u.scheme not in ("postgresql", "postgres"):
        raise ValueError("FED_DISCOVER supports postgresql:// connections only")
    q = parse_qs(u.query)
    pg = psycopg.connect(host=u.hostname, port=u.port or 5432, dbname=(u.path or "/").lstrip("/"),
                         user=c.user, password=c.password, connect_timeout=8, sslmode=q.get("sslmode", ["prefer"])[0],
                         options="-c default_transaction_read_only=on -c statement_timeout=60000")
    return pg, q.get("schema", [None])[0]


def run(ctx):
    pg, only_schema = _connect(ctx.conn_name)
    with pg:
        rows = pg.execute("""
            SELECT c.table_schema, c.table_name, c.column_name, c.data_type, c.character_maximum_length,
                   c.numeric_precision, c.numeric_scale, c.ordinal_position,
                   GREATEST(COALESCE(cl.reltuples, 0), 0)::bigint
            FROM information_schema.columns c
            JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
            LEFT JOIN pg_namespace n ON n.nspname = c.table_schema
            LEFT JOIN pg_class cl ON cl.relname = c.table_name AND cl.relnamespace = n.oid
            WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema') AND t.table_type IN ('BASE TABLE', 'VIEW')
              AND (%(s)s::text IS NULL OR c.table_schema = %(s)s)
            ORDER BY c.table_schema, c.table_name, c.ordinal_position""", {"s": only_schema}).fetchall()
    for r in rows:
        ctx.emit(*r)
/

CREATE OR REPLACE PYSHIELD SCALAR SCRIPT FED_FETCH(conn_name VARCHAR(128), src_schema VARCHAR(128),
                                                  src_table VARCHAR(128), src_columns VARCHAR(2000000))
EMITS (...) AS
import datetime
import decimal
import json
import psycopg
from psycopg import sql
from urllib.parse import parse_qs, urlparse


def run(ctx):
    cols = json.loads(ctx.src_columns)
    if len(cols) != exa.meta.output_column_count:
        raise ValueError("view EMITS has %d columns, source list has %d" % (exa.meta.output_column_count, len(cols)))
    types = [exa.meta.output_columns[i].sql_type.upper() for i in range(len(cols))]
    c = exa.get_connection(ctx.conn_name)
    u = urlparse(c.address)
    q = sql.SQL("SELECT {} FROM {}.{}").format(sql.SQL(", ").join(sql.Identifier(x) for x in cols),
                                               sql.Identifier(ctx.src_schema), sql.Identifier(ctx.src_table))
    with psycopg.connect(host=u.hostname, port=u.port or 5432, dbname=(u.path or "/").lstrip("/"), user=c.user,
                         password=c.password, connect_timeout=8,
                         sslmode=parse_qs(u.query).get("sslmode", ["prefer"])[0],
                         options="-c default_transaction_read_only=on -c statement_timeout=300000") as pg:
        with pg.cursor(name="fed_fetch") as cur:          # server-side cursor: constant memory
            cur.itersize = 5000
            cur.execute(q)
            for row in cur:
                out = []
                for v, t in zip(row, types):
                    if v is None:
                        out.append(None)
                    elif t.startswith("VARCHAR") or t.startswith("CHAR"):
                        out.append(v if isinstance(v, str) else json.dumps(v, default=str) if isinstance(v, (dict, list)) else str(v))
                    elif t.startswith("DOUBLE"):
                        out.append(float(v))
                    elif t.startswith("DECIMAL"):
                        out.append(decimal.Decimal(str(v)) if not isinstance(v, decimal.Decimal) else v)
                    elif t.startswith("TIMESTAMP") and isinstance(v, datetime.datetime) and v.tzinfo is not None:
                        out.append(v.astimezone(datetime.timezone.utc).replace(tzinfo=None))
                    else:
                        out.append(v)
                ctx.emit(*out)
/

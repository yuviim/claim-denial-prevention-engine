"""
Data source types for Integrations > Add data source: the connection fields each engine needs, what has to be in
place before connecting, and the exact setup SQL.

LIVE  = connected and federated right now through the integration service (PostgreSQL via PYSHIELD + psycopg).
SETUP = Exasol connects these through JDBC virtual schemas / the Cloud Storage Extension, which need a full Exasol
        edition (Exasol Personal nano cannot run IMPORT FROM JDBC). The UI generates the setup SQL instead.
Secrets typed into the form are never put into generated SQL (placeholders only).
"""


def F(key, label, kind="text", default=None, placeholder="", hint=None, required=True, options=None, width=1):
    return {"key": key, "label": label, "kind": kind, "default": default, "placeholder": placeholder, "hint": hint,
            "required": required, "options": options, "width": width}


TYPES = {
    "postgresql": {
        "label": "PostgreSQL", "mode": "live", "badge": "PG", "blurb": "Live federation: queried in place, nothing copied",
        "fields": [
            F("host", "Host", placeholder="db.example.org", hint="As seen from the Exasol database. Local demo: 10.88.0.1"),
            F("port", "Port", "number", 5432),
            F("database", "Database", placeholder="payer_portal"),
            F("user", "User", placeholder="read_only_user", hint="A read-only role"),
            F("password", "Password", "password", placeholder="\u2022\u2022\u2022\u2022\u2022\u2022",
              hint="Stored only inside an encrypted Exasol CONNECTION"),
            F("sslmode", "SSL mode", "select", "prefer", options=["disable", "prefer", "require", "verify-full"],
              hint="require / verify-full for anything outside your network"),
            F("schema", "Schema filter", placeholder="all schemas", required=False,
              hint="Optional: only discover tables in this schema"),
        ],
        "requirements": [
            "Network route from the Exasol database to the host on the port (firewall / security group open)",
            "pg_hba.conf allows connections from the Exasol host for this user",
            "A read-only role: CONNECT on the database, USAGE on the schema, SELECT on the tables",
            "TLS enabled on the server if you choose SSL mode require / verify-full",
            "No driver to install: FirstPass federates PostgreSQL through its Python runtime in Exasol",
        ],
    },
    "mysql": {
        "label": "MySQL / MariaDB", "mode": "setup", "badge": "My", "blurb": "JDBC virtual schema",
        "fields": [
            F("host", "Host", placeholder="mysql.example.org"),
            F("port", "Port", "number", 3306),
            F("database", "Database", placeholder="billing"),
            F("user", "User", placeholder="exasol_reader"),
            F("password", "Password", "password", hint="Not used here; the setup SQL shows a placeholder"),
            F("ssl", "TLS", "select", "true", options=["true", "false"], hint="useSSL / requireSSL on the JDBC URL"),
        ],
        "requirements": [
            "Full Exasol edition (SaaS or on-premises) with JDBC virtual schemas",
            "MySQL Connector/J JDBC driver uploaded to BucketFS and registered",
            "Exasol virtual-schema JAR for MySQL in BucketFS + an adapter script",
            "User with SELECT on the database; host-based access allowed from Exasol",
            "Port 3306 reachable from Exasol",
        ],
    },
    "sqlserver": {
        "label": "SQL Server", "mode": "setup", "badge": "MS", "blurb": "JDBC virtual schema",
        "fields": [
            F("host", "Server", placeholder="sql01.corp.local or myserver.database.windows.net"),
            F("instance", "Named instance", placeholder="optional, e.g. SQLEXPRESS", required=False),
            F("port", "Port", "number", 1433),
            F("database", "Database", placeholder="RevenueCycle"),
            F("schema", "Schema", default="dbo"),
            F("auth", "Authentication", "select", "SQL Server login",
              options=["SQL Server login", "Microsoft Entra ID (Azure AD) password"]),
            F("user", "User", placeholder="exasol_reader"),
            F("password", "Password", "password", hint="Not used here; the setup SQL shows a placeholder"),
            F("encrypt", "Encrypt", "select", "true", options=["true", "false"]),
            F("trust_cert", "Trust server certificate", "select", "false", options=["false", "true"],
              hint="true only for self-signed certificates in test"),
        ],
        "requirements": [
            "Full Exasol edition with JDBC virtual schemas",
            "Microsoft JDBC Driver for SQL Server (mssql-jdbc) in BucketFS",
            "Exasol virtual-schema JAR for SQL Server + an adapter script",
            "TCP/IP enabled on the instance; port (default 1433) reachable from Exasol",
            "Login mapped to a database user with db_datareader (or SELECT on the schema)",
        ],
    },
    "oracle": {
        "label": "Oracle", "mode": "setup", "badge": "Or", "blurb": "JDBC virtual schema",
        "fields": [
            F("host", "Host", placeholder="oracle.example.org"),
            F("port", "Port", "number", 1521),
            F("conn_type", "Connect by", "select", "Service name", options=["Service name", "SID"]),
            F("service", "Service name / SID", placeholder="ORCLPDB1"),
            F("schema", "Schema (owner)", placeholder="CLAIMS", hint="The schema whose tables you want"),
            F("user", "User", placeholder="EXASOL_READER"),
            F("password", "Password", "password", hint="Not used here; the setup SQL shows a placeholder"),
        ],
        "requirements": [
            "Full Exasol edition with JDBC virtual schemas",
            "Oracle JDBC driver (ojdbc11) in BucketFS",
            "Exasol virtual-schema JAR for Oracle + an adapter script",
            "Listener reachable from Exasol (default 1521)",
            "User with CREATE SESSION and SELECT on the schema's tables (or SELECT ANY TABLE)",
        ],
    },
    "snowflake": {
        "label": "Snowflake", "mode": "setup", "badge": "Sf", "blurb": "JDBC virtual schema",
        "fields": [
            F("account", "Account identifier", placeholder="myorg-myaccount",
              hint="orgname-account_name (from Snowflake: Admin \u203a Accounts)"),
            F("warehouse", "Warehouse", placeholder="ANALYTICS_WH"),
            F("database", "Database", placeholder="RCM"),
            F("schema", "Schema", default="PUBLIC"),
            F("role", "Role", placeholder="optional, e.g. EXASOL_READER", required=False),
            F("user", "User", placeholder="EXASOL_SVC"),
            F("auth", "Authentication", "select", "Key pair (recommended)", options=["Key pair (recommended)", "Password"]),
            F("password", "Password / key passphrase", "password", required=False,
              hint="Not used here; the setup SQL shows a placeholder"),
        ],
        "requirements": [
            "Full Exasol edition with JDBC virtual schemas",
            "Snowflake JDBC driver in BucketFS",
            "Service user with a role that has USAGE on the warehouse, database and schema, and SELECT on the tables",
            "Key-pair auth: public key registered on the user; private key file in BucketFS",
            "Snowflake network policy allows the Exasol cluster's egress IP",
        ],
    },
    "s3": {
        "label": "Amazon S3 (Parquet/CSV)", "mode": "setup", "badge": "S3", "blurb": "Cloud Storage Extension import",
        "fields": [
            F("bucket", "Bucket", placeholder="rcm-data-lake"),
            F("prefix", "Path prefix", placeholder="remittances/2026/", required=False),
            F("region", "Region", default="us-east-1"),
            F("file_format", "File format", "select", "PARQUET", options=["PARQUET", "CSV", "ORC", "AVRO"]),
            F("auth", "Authentication", "select", "Access key", options=["Access key", "IAM role (instance profile)"]),
            F("access_key_id", "Access key ID", placeholder="AKIA\u2026", required=False),
            F("secret_key", "Secret access key", "password", required=False,
              hint="Not used here; the setup SQL shows a placeholder"),
            F("endpoint", "Custom endpoint", placeholder="optional, S3-compatible storage", required=False),
        ],
        "requirements": [
            "Exasol Cloud Storage Extension deployed in the database",
            "IAM policy with s3:ListBucket on the bucket and s3:GetObject on the prefix",
            "Exasol can reach the S3 endpoint (VPC endpoint or internet egress)",
            "A target table in Exasol whose columns match the files",
        ],
    },
}


def missing(kind, v):
    return [f["label"] for f in TYPES[kind]["fields"] if f["required"] and f["kind"] != "password"
            and v.get(f["key"]) in (None, "")]


def setup_sql(kind, name, v):
    """Setup SQL for a full Exasol edition from the type's own fields. Never contains a real secret."""
    n = (name or "MY_SOURCE").upper()
    g = lambda k, d: (str(v.get(k)) if v.get(k) not in (None, "") else d)   # noqa: E731
    if kind == "s3":
        endpoint = g("endpoint", f"s3.{g('region', 'us-east-1')}.amazonaws.com")
        path = f"s3a://{g('bucket', '<bucket>')}/{g('prefix', '').lstrip('/')}"
        ext = {"PARQUET": "*.parquet", "CSV": "*.csv", "ORC": "*.orc", "AVRO": "*.avro"}[g("file_format", "PARQUET")]
        creds = ("TO '' USER '' IDENTIFIED BY 'S3_ACCESS_KEY=" + g("access_key_id", "<access-key-id>")
                 + ";S3_SECRET_KEY=<secret-access-key>'") if g("auth", "Access key") == "Access key" else \
            "-- IAM role: credentials come from the instance profile, none stored\n  TO '' USER '' IDENTIFIED BY ''"
        return f"""-- Amazon S3 via the Exasol Cloud Storage Extension (deploy it once per database)
CREATE OR REPLACE CONNECTION FED_{n}_S3
  {creds};

CREATE TABLE FEDERATED.{n}__DATA ( ... );   -- columns matching the {g('file_format', 'PARQUET')} files

IMPORT INTO FEDERATED.{n}__DATA
FROM SCRIPT CLOUD_STORAGE_EXTENSION.IMPORT_PATH WITH
  BUCKET_PATH     = '{path.rstrip('/')}/{ext}'
  DATA_FORMAT     = '{g('file_format', 'PARQUET')}'
  S3_ENDPOINT     = '{endpoint}'
  CONNECTION_NAME = 'FED_{n}_S3';"""
    host, port = g("host", "<host>"), g("port", "")
    if kind == "mysql":
        url = f"jdbc:mysql://{host}:{port or 3306}/{g('database', '<database>')}?useSSL={g('ssl', 'true')}" \
              f"&requireSSL={g('ssl', 'true')}"
        vs, adapter = f"CATALOG_NAME = '{g('database', '<database>')}'", "MYSQL"
    elif kind == "sqlserver":
        server = host + ("\\" + v["instance"] if v.get("instance") else "")
        url = (f"jdbc:sqlserver://{server}:{port or 1433};databaseName={g('database', '<database>')};"
               f"encrypt={g('encrypt', 'true')};trustServerCertificate={g('trust_cert', 'false')}")
        if g("auth", "").startswith("Microsoft Entra"):
            url += ";authentication=ActiveDirectoryPassword"
        vs, adapter = f"CATALOG_NAME = '{g('database', '<database>')}' SCHEMA_NAME = '{g('schema', 'dbo')}'", "SQLSERVER"
    elif kind == "oracle":
        svc = g("service", "<service>")
        url = (f"jdbc:oracle:thin:@//{host}:{port or 1521}/{svc}" if g("conn_type", "Service name") == "Service name"
               else f"jdbc:oracle:thin:@{host}:{port or 1521}:{svc}")
        vs, adapter = f"SCHEMA_NAME = '{g('schema', '<SCHEMA>').upper()}'", "ORACLE"
    else:   # snowflake
        params = [f"warehouse={g('warehouse', '<warehouse>')}", f"db={g('database', '<database>')}",
                  f"schema={g('schema', 'PUBLIC')}"] + ([f"role={v['role']}"] if v.get("role") else [])
        key_pair = g("auth", "").startswith("Key pair")
        if key_pair:
            params.append("private_key_file=/buckets/bfsdefault/default/keys/" + n.lower() + "_rsa_key.p8")
        url = f"jdbc:snowflake://{g('account', '<account>')}.snowflakecomputing.com/?" + "&".join(params)
        vs, adapter = f"CATALOG_NAME = '{g('database', '<database>')}' SCHEMA_NAME = '{g('schema', 'PUBLIC')}'", "SNOWFLAKE"
    secret = "'<private-key-passphrase>'" if kind == "snowflake" and g("auth", "").startswith("Key pair") else "'<password>'"
    return f"""-- {TYPES[kind]['label']} as a JDBC virtual schema (full Exasol edition)
-- prerequisites: {TYPES[kind]['label']} JDBC driver + Exasol virtual-schema JAR in BucketFS,
--                adapter script ADAPTER.{adapter}_ADAPTER created once
CREATE OR REPLACE CONNECTION FED_{n}
  TO '{url}'
  USER '{g('user', '<user>')}' IDENTIFIED BY {secret};

CREATE VIRTUAL SCHEMA {n}
  USING ADAPTER.{adapter}_ADAPTER
  WITH CONNECTION_NAME = 'FED_{n}'
       {vs};

-- then query live, e.g.  SELECT * FROM {n}.<table> LIMIT 10;"""

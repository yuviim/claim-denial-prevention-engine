#!/usr/bin/env bash
# Claims Shield — start Dash Server (http://127.0.0.1:5100) with the Exasol profiles it needs.
#
# Profile `claims-shield-app` (created once via MCP exasol_profile_create_local; the app binds this):
#   user claims_shield_app -> least privilege (udfs/setup_app_user.py): SELECT on the schema,
#   EXECUTE on the Claims Shield UDFs/scripts, UPDATE claims, INSERT/UPDATE claim_scores,
#   INSERT claim_actions. All writes go through shield_claim_action's business rules.
#
# Profile `claims-shield-ro` (bootstrapped on startup if missing):
#   user mcp_readonly  -> SELECT-only on STARTER_KIT. Dashboards can read claims, scores and
#   denial history but cannot modify anything, even if an app had a bug.
#   tls_verify=false   -> Starter Kit uses a self-signed cert (still TLS-encrypted).
# The password is read from the Starter Kit credential file into an env var at launch;
# Dash Server stores only the env-var NAME in its GitOps repo, never the secret.
set -euo pipefail
DASH_SERVER_HOME="${DASH_SERVER_HOME:-$HOME/dash-server}"
CRED="$HOME/.exasol-starter-kit/credentials/mcp_readonly_password"

if curl -s -o /dev/null --max-time 2 http://127.0.0.1:5100/apps/demo; then
  echo "dash-server already running on http://127.0.0.1:5100"; exit 0
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
export CLAIMS_SHIELD_RO_PASSWORD="$(cat "$CRED")"
# shared token for the local integration service (Integrations > Add data source); not a DB credential
export FIRSTPASS_INTEGRATION_TOKEN="$(cat "$HOME/.exasol-starter-kit/credentials/integration_service_token")"
export CLAIMS_SHIELD_APP_PASSWORD="$(cat "$HOME/.exasol-starter-kit/credentials/claims_shield_app_password")"
export DASH_SERVER_EXASOL_PROFILE_NAME="claims-shield-ro"
export DASH_SERVER_EXASOL_DSN="127.0.0.1:8563"
export DASH_SERVER_EXASOL_USER="mcp_readonly"
export DASH_SERVER_EXASOL_SECRET_ENV_VAR="CLAIMS_SHIELD_RO_PASSWORD"
export DASH_SERVER_EXASOL_CREDENTIAL_MODE="password"
export DASH_SERVER_EXASOL_BACKEND="onprem"
export DASH_SERVER_EXASOL_TLS_VERIFY="false"
export DASH_SERVER_EXASOL_DESCRIPTION="Claims Shield read-only (mcp_readonly on STARTER_KIT)"
export DASH_SERVER_EXASOL_STATEMENT_TIMEOUT_SECONDS="60"
export DASH_SERVER_EXASOL_ROW_LIMIT="50000"

# Federation: EHR PostgreSQL in the Exasol VM (a VM restart stops it)
"$HERE/../federation/start_ehr_postgres.sh" >/dev/null 2>&1 || echo "warning: EHR Postgres did not start" >&2

# Kafka streaming: broker in the VM + stream processor (background)
"$HERE/../streaming/start_streaming.sh" >/dev/null 2>&1 || echo "warning: streaming did not start" >&2

# FHIR R4: local HAPI server (VM) + sync loop into Exasol schema FHIR
"$HERE/../fhir/start_fhir.sh" >/dev/null 2>&1 || echo "warning: FHIR connector did not start" >&2

# Integration service: self-service data sources (runs as CLAIMS_SHIELD_INTEGRATOR, 127.0.0.1:4910)
"$HERE/../federation/start_integration_service.sh" >/dev/null 2>&1 || echo "warning: integration service did not start" >&2

# Import service: 837P / 835 / CSV file import (runs as CLAIMS_SHIELD_IMPORTER, 127.0.0.1:4911)
"$HERE/../ingest/start_ingest_service.sh" >/dev/null 2>&1 || echo "warning: import service did not start" >&2

# MLflow tracking server + registry (127.0.0.1:5001) for Model Health
nohup "$HERE/../monitoring/start_mlflow.sh" > "$HERE/../monitoring/mlflow.log" 2>&1 &

# Ask Shield: Exasol MCP server (read-only, PHI-free user) on 127.0.0.1:4896, in the background
nohup "$HERE/start_ask_mcp.sh" > "$HERE/ask-mcp.log" 2>&1 &

cd "$DASH_SERVER_HOME"
exec .venv/bin/dash-server

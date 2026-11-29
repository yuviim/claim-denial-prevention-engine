#!/usr/bin/env bash
# Claims Shield — Exasol MCP server for Ask Shield, as a local HTTP service on 127.0.0.1:4896.
#
# * Runs as CLAIMS_SHIELD_ASK (udfs/setup_ask_user.py): SELECT only, no PATIENTS / ELIGIBILITY,
#   PHI-safe views. The database - not the prompt - stops the LLM from writing data or reading PHI.
# * enable_write_query=false and no BucketFS writes in the MCP server settings as a second layer.
# * Bound to 127.0.0.1 only. --no-auth is acceptable for a single-user local demo; put the server
#   behind the MCP server's OAuth support (see its docs) before exposing it on a network.
# * Credentials stay operator-side: the Dash app only knows the URL http://127.0.0.1:4896/mcp
set -euo pipefail
PORT="${ASK_MCP_PORT:-4896}"
if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:${PORT}/mcp"; then
  echo "Ask Shield MCP server already listening on ${PORT}"; exit 0
fi
export EXA_DSN="127.0.0.1:8563"
export EXA_USER="claims_shield_ask"
export EXA_PASSWORD="$(cat "$HOME/.exasol-starter-kit/credentials/claims_shield_ask_password")"
export EXA_SSL_CERT_VALIDATION="no"     # Starter Kit self-signed cert (connection is still TLS)
export EXA_MCP_SETTINGS='{"enable_read_query": true, "enable_write_query": false, "enable_write_bucketfs": false, "enable_summarize_table": true, "enable_query_profiling": false}'
exec "$HOME/.local/bin/uvx" --from exasol-mcp-server@2.1.0 exasol-mcp-server-http \
     --host 127.0.0.1 --port "$PORT" --no-auth

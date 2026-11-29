#!/usr/bin/env bash
# Claims Shield — start the local FHIR server (VM) and the FHIR sync loop (Mac, every 15 min, pid file).
#   kill "$(cat fhir/sync.pid)"   stop the loop
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
"$HERE/start_fhir_server.sh" >/dev/null
if [ -f "$HERE/sync.pid" ] && kill -0 "$(cat "$HERE/sync.pid")" 2>/dev/null; then
  echo "FHIR sync already running (pid $(cat "$HERE/sync.pid"))"; exit 0
fi
cd "$HERE"
nohup ../.venv/bin/python -u sync_fhir.py --source local-hapi --loop 900 --reseed-local >> sync.log 2>&1 &
echo $! > "$HERE/sync.pid"
echo "FHIR sync loop started (pid $!)"

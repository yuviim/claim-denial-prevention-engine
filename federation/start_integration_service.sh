#!/usr/bin/env bash
# FirstPass — start the local integration service (127.0.0.1:4910) in the background (pid file). Idempotent.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
if curl -s -o /dev/null --max-time 2 http://127.0.0.1:4910/health; then echo "integration service already running"; exit 0; fi
cd "$HERE"
nohup ../.venv/bin/python -u integration_service.py >> integration_service.log 2>&1 &
echo $! > "$HERE/integration_service.pid"
for i in $(seq 1 20); do curl -s -o /dev/null --max-time 1 http://127.0.0.1:4910/health && { echo "integration service started (pid $!)"; exit 0; }; sleep 0.5; done
echo "integration service did not start (see federation/integration_service.log)" >&2; exit 1

#!/usr/bin/env bash
# FirstPass — start the local import service (127.0.0.1:4911) in the background (pid file). Idempotent.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
if curl -s -o /dev/null --max-time 2 http://127.0.0.1:4911/health; then echo "import service already running"; exit 0; fi
cd "$HERE"
nohup ../.venv/bin/python -u ingest_service.py >> ingest_service.log 2>&1 &
echo $! > "$HERE/ingest_service.pid"
for i in $(seq 1 20); do curl -s -o /dev/null --max-time 1 http://127.0.0.1:4911/health && { echo "import service started (pid $!)"; exit 0; }; sleep 0.5; done
echo "import service did not start (see ingest/ingest_service.log)" >&2; exit 1

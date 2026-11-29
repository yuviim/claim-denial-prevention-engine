#!/usr/bin/env bash
# Claims Shield — start Kafka (in the Exasol VM) and the stream processor (on the Mac, background, pid file).
#   streaming/start_streaming.sh            start (idempotent)
#   kill "$(cat streaming/processor.pid)"   stop the processor cleanly (SIGTERM -> processor_stopped logged)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
"$HERE/start_kafka.sh" >/dev/null
if [ -f "$HERE/processor.pid" ] && kill -0 "$(cat "$HERE/processor.pid")" 2>/dev/null; then
  echo "stream processor already running (pid $(cat "$HERE/processor.pid"))"
else
  cd "$HERE"
  nohup ../.venv/bin/python -u stream_processor.py >> logs-processor.out 2>&1 &
  echo $! > "$HERE/processor.pid"
  echo "stream processor started (pid $!)"
fi
cd "$HERE"

# alert dispatcher: evaluates alert rules in Exasol every 30 s, delivers to Kafka (+ Slack if configured)
if [ -f "$HERE/dispatcher.pid" ] && kill -0 "$(cat "$HERE/dispatcher.pid")" 2>/dev/null; then
  echo "alert dispatcher already running (pid $(cat "$HERE/dispatcher.pid"))"
else
  nohup ../.venv/bin/python -u alert_dispatcher.py >> logs-dispatcher.out 2>&1 &
  echo $! > "$HERE/dispatcher.pid"
  echo "alert dispatcher started (pid $!)"
fi

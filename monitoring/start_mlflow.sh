#!/usr/bin/env bash
# Claims Shield — MLflow tracking server + model registry on 127.0.0.1:5001
# (port 5000 is taken by macOS AirPlay Receiver). Backend: the project's sqlite mlflow.db (runs from
# training/claims_shield_training.ipynb); artifacts in mlartifacts/. Local, no auth: demo only.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if curl -s -o /dev/null --max-time 2 http://127.0.0.1:5001/health; then echo "MLflow already running on 5001"; exit 0; fi
cd "$ROOT"
export MLFLOW_DISABLE_AGENT_HINT=1
exec .venv/bin/mlflow server --backend-store-uri "sqlite:///$ROOT/mlflow.db" \
     --default-artifact-root "$ROOT/mlartifacts" --host 127.0.0.1 --port 5001

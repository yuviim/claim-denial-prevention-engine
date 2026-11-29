#!/usr/bin/env python3
"""
Claims Shield — keep the MLflow model registry in sync with what Exasol actually runs.

For each registered Claims Shield model, the version whose run is tagged with the deployed BucketFS
model_version (models/CURRENT, read inside Exasol via STARTER_KIT.MODEL_INFO) gets the alias
`champion` and the tags bucketfs_version / bucketfs_dir / deployed_feature_lib.
Run after training/deploy_models.sh PROMOTE=1 ... so MLflow and BucketFS never disagree.

    .venv/bin/python monitoring/sync_registry.py
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
import mlflow  # noqa: E402
from mlflow.tracking import MlflowClient  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "udfs"))
from shield_db import connect  # noqa: E402

MODELS = ["claims_shield_denial_risk", "claims_shield_prior_auth", "claims_shield_coding_checker"]


def main():
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:5001"))
    client = MlflowClient()
    manifest = json.loads(connect().execute("SELECT STARTER_KIT.MODEL_INFO()").fetchval())
    deployed = manifest["current"]
    print(f"deployed in Exasol (BucketFS CURRENT): {deployed}")
    for name in MODELS:
        versions = client.search_model_versions(f"name = '{name}'")
        match = [v for v in versions if client.get_run(v.run_id).data.tags.get("model_version") == deployed]
        if not match:
            print(f"  {name}: no registered version for {deployed} - retrain/register first")
            continue
        v = max(match, key=lambda x: int(x.version))
        client.set_registered_model_alias(name, "champion", v.version)
        for k, val in {"bucketfs_version": deployed, "bucketfs_dir": manifest["bucketfs_dir"],
                       "deployed_feature_lib": manifest["libraries"]["feature_lib"]}.items():
            client.set_model_version_tag(name, v.version, k, val)
        print(f"  {name}: v{v.version} -> alias 'champion' (run {v.run_id[:8]})")


if __name__ == "__main__":
    main()

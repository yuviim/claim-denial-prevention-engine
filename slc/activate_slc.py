#!/usr/bin/env python3
"""
Claims Shield — register the custom SLC under the alias PYSHIELD and smoke-test it.

* Keeps every existing SCRIPT_LANGUAGES entry (PYTHON3, R, JAVA, RUST, ...) untouched;
  only adds/replaces the PYSHIELD alias. The built-in PYTHON3 keeps working.
* ALTER SYSTEM (persists across restarts) — use --session to try it without changing the system.
* Smoke test trains a tiny XGBoost + LightGBM + sklearn model inside a UDF, which proves the
  native libs (libxgboost.so, lib_lightgbm.so, libgomp/OpenMP) load in the UDF sandbox, and
  checks the BucketFS model directory is visible.

    python3 slc/activate_slc.py                       # system-wide, python3_shield_v1
    python3 slc/activate_slc.py --slc-name python3_shield_v2
    python3 slc/activate_slc.py --session             # current session only
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import pyexasol

PW_FILE = Path.home() / ".exasol-starter-kit/credentials/personal_sys_password"
ALIAS = "PYSHIELD"


def connect(schema="STARTER_KIT"):
    return pyexasol.connect(
        dsn=os.getenv("EXA_DSN", "127.0.0.1:8563"),
        user=os.getenv("EXA_USER", "sys"),
        password=os.getenv("EXA_PASSWORD") or PW_FILE.read_text().strip(),
        encryption=True, websocket_sslopt={"cert_reqs": 0}, schema=schema,
    )


def activation_entry(slc_name: str, bfs="bfsdefault", bucket="default") -> str:
    path = f"{bfs}/{bucket}/{slc_name}"
    return f"{ALIAS}=localzmq+protobuf:///{path}?lang=python#buckets/{path}/exaudf/exaudfclient"


SMOKE_TEST = f"""
CREATE OR REPLACE {ALIAS} SCALAR SCRIPT shield_slc_smoke_test() RETURNS VARCHAR(2000) AS
import json, os, platform, sys
import numpy as np, pandas as pd, sklearn, joblib, xgboost as xgb, lightgbm as lgb
from sklearn.linear_model import LogisticRegression

def run(ctx):
    rng = np.random.default_rng(0)
    X = rng.normal(size=(400, 5)); y = (X[:, 0] + 0.5 * X[:, 1] > 0).astype(int)
    xm = xgb.XGBClassifier(n_estimators=20, max_depth=3, n_jobs=2).fit(X, y)
    contribs = xm.get_booster().predict(xgb.DMatrix(X[:1]), pred_contribs=True)
    lm = lgb.LGBMClassifier(n_estimators=20, verbose=-1).fit(X, y)
    sk = LogisticRegression().fit(X, y)
    return json.dumps({{
        "python": sys.version.split()[0], "arch": platform.machine(),
        "xgboost": xgb.__version__, "lightgbm": lgb.__version__, "sklearn": sklearn.__version__,
        "numpy": np.__version__, "pandas": pd.__version__, "joblib": joblib.__version__,
        "xgb_acc": round(float((xm.predict(X) == y).mean()), 3),
        "lgb_acc": round(float((lm.predict(X) == y).mean()), 3),
        "sk_acc": round(float((sk.predict(X) == y).mean()), 3),
        "shap_contribs_ok": contribs.shape == (1, 6),
        "models_dir_visible": os.path.isdir("/buckets/bfsdefault/default/claims_shield/models"),
    }})
/
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--slc-name", default="python3_shield_v1")
    ap.add_argument("--session", action="store_true", help="activate for this session only")
    args = ap.parse_args()

    conn = connect()
    current = conn.execute(
        "SELECT SESSION_VALUE, SYSTEM_VALUE FROM EXA_PARAMETERS WHERE PARAMETER_NAME = 'SCRIPT_LANGUAGES'"
    ).fetchone()
    base = current[0] if args.session else current[1]
    entries = [e for e in base.split() if not e.upper().startswith(f"{ALIAS}=")]
    entries.append(activation_entry(args.slc_name))
    new_value = " ".join(entries)

    scope = "SESSION" if args.session else "SYSTEM"
    conn.execute(f"ALTER {scope} SET SCRIPT_LANGUAGES = {{v}}", {"v": new_value})
    print(f"ALTER {scope} SET SCRIPT_LANGUAGES:\n  " + "\n  ".join(entries))

    if not args.session:  # system changes apply to new sessions
        conn.close()
        conn = connect()

    conn.execute(SMOKE_TEST)
    result = json.loads(conn.execute("SELECT shield_slc_smoke_test()").fetchval())
    print("\nSmoke test (running inside Exasol):")
    print(json.dumps(result, indent=2))
    ok = all(result[k] for k in ("shap_contribs_ok", "models_dir_visible")) and result["xgb_acc"] > 0.9
    print("\nPYSHIELD SLC is ready." if ok else "\nSmoke test FAILED - see output above.")
    conn.close()
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()

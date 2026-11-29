# ---
# jupyter:
#   jupytext:
#     formats: ipynb,py:percent
#   kernelspec:
#     display_name: Claims Shield (.venv)
#     language: python
#     name: claims-shield
# ---

# %% [markdown]
# # Claims Shield — Brick 4: model training
#
# Trains the three models that the PYSHIELD UDFs will run **inside Exasol**:
#
# | Model | Library | Question it answers | Artifact |
# |---|---|---|---|
# | `denial_risk_scorer` | XGBoost | Will this claim be denied? → risk score 0-100 + top-3 SHAP factors | `denial_risk_xgb.ubj` + spec |
# | `prior_auth_predictor` | LightGBM | Does this service need prior auth with this payer? (learned from 835 CO-197 history) | `prior_auth_lgbm.txt` + spec |
# | `coding_accuracy_checker` | scikit-learn | Is ICD-10 ↔ CPT ↔ modifier coding consistent? → PASS/WARN/FAIL + reason | `coding_checker.joblib` |
#
# **Validation design:** train on claims *before* the Claims Shield go-live (2026-05-31), with a random 20% of
# that period held out for early stopping and threshold selection. Test on claims *after* go-live, which is
# out-of-time and has a different mix of risk factors. This is the honest view of how the models behave in production.
#
# Library versions are pinned to the PYSHIELD SLC (`requirements-train.txt` ↔ `slc/slc-freeze.txt`).

# %%
import hashlib
import json
import os
import subprocess
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path

import joblib
import lightgbm as lgb
import matplotlib.pyplot as plt
import mlflow
import numpy as np
import pandas as pd
import pyexasol
import sklearn
import xgboost as xgb
from sklearn.calibration import calibration_curve
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (average_precision_score, brier_score_loss, f1_score, precision_score,
                             recall_score, roc_auc_score)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

warnings.filterwarnings("ignore", category=UserWarning)
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

ROOT = Path.cwd().parent if Path.cwd().name == "training" else Path.cwd()
sys.path.insert(0, str(ROOT / "training"))
import shield_features as sf  # noqa: E402

MODEL_VERSION = "v1"
GO_LIVE = pd.Timestamp("2026-05-31")
SEED = 42
OUT = ROOT / "models" / MODEL_VERSION
OUT.mkdir(parents=True, exist_ok=True)
BUCKET_MODEL_DIR = f"/buckets/bfsdefault/default/claims_shield/models/{MODEL_VERSION}"

print("xgboost", xgb.__version__, "| lightgbm", lgb.__version__, "| sklearn", sklearn.__version__,
      "| numpy", np.__version__, "| pandas", pd.__version__)

# %% [markdown]
# ## 1. Load features from Exasol
# Refresh the `claim_features` training snapshot from the live view, then pull every adjudicated claim
# (PAID / DENIED). The reference tables are pulled too, because the coding checker embeds them.

# %%
PW_FILE = Path.home() / ".exasol-starter-kit/credentials/personal_sys_password"
conn = pyexasol.connect(
    dsn=os.getenv("EXA_DSN", "127.0.0.1:8563"), user=os.getenv("EXA_USER", "sys"),
    password=os.getenv("EXA_PASSWORD") or PW_FILE.read_text().strip(),
    encryption=True, websocket_sslopt={"cert_reqs": 0}, schema="STARTER_KIT", compression=True,
)
conn.execute("CREATE OR REPLACE TABLE claim_features AS SELECT * FROM claim_features_v")

STR_COLS = ["CLAIM_ID", "PATIENT_ID", "PAYER_ID", "PROVIDER_ID", "CODER_ID", "CPT_CODE", "MODIFIER",
            "ICD10_CODE", "PLACE_OF_SERVICE", "STATUS", "PAYER_TYPE", "SPECIALTY", "PLAN_TYPE",
            "CODER_CREDENTIAL", "DENIAL_CARC", "RARC_CODE"]
df = conn.export_to_pandas(
    """SELECT f.*, dh.rarc_code
       FROM claim_features f LEFT JOIN denial_history dh ON dh.claim_id = f.claim_id
       WHERE f.is_denied IS NOT NULL""",
    callback_params={"dtype": {c: str for c in STR_COLS}},
)
df.columns = df.columns.str.lower()
df["service_date"] = pd.to_datetime(df["service_date"])

icd_ref = conn.export_to_pandas("SELECT * FROM code_reference WHERE code_system = 'ICD-10-CM'",
                                callback_params={"dtype": str})
cpt_ref = conn.export_to_pandas("SELECT * FROM code_reference WHERE code_system = 'CPT'",
                                callback_params={"dtype": str})
xwalk = conn.export_to_pandas("SELECT * FROM cpt_icd_crosswalk", callback_params={"dtype": str})
for t in (icd_ref, cpt_ref, xwalk):
    t.columns = t.columns.str.lower()

pre, post = df[df.service_date < GO_LIVE], df[df.service_date >= GO_LIVE]
train, val = train_test_split(pre, test_size=0.2, stratify=pre["is_denied"], random_state=SEED)
test = post
print(f"adjudicated claims: {len(df):,}  |  train {len(train):,}  val {len(val):,}  test (post go-live) {len(test):,}")
print(f"denial rate  train {train.is_denied.mean():.2%}  val {val.is_denied.mean():.2%}  test {test.is_denied.mean():.2%}")

# %% [markdown]
# ## 2. Denial risk scorer (XGBoost)

# %%
spec_dr = sf.fit_spec(train, "denial_risk", label="is_denied")
X = {k: sf.transform(d, spec_dr) for k, d in [("train", train), ("val", val), ("test", test)]}
y = {k: d["is_denied"].to_numpy() for k, d in [("train", train), ("val", val), ("test", test)]}
names = spec_dr["feature_names"]
print(f"{len(names)} features")

dm = {k: xgb.DMatrix(X[k], label=y[k], feature_names=names) for k in X}
xgb_params = dict(objective="binary:logistic", eval_metric=["logloss", "aucpr"], tree_method="hist",
                  max_depth=4, eta=0.05, subsample=0.8, colsample_bytree=0.8, min_child_weight=5,
                  reg_lambda=1.0, seed=SEED, nthread=4)
bst = xgb.train(xgb_params, dm["train"], num_boost_round=2000, evals=[(dm["train"], "train"), (dm["val"], "val")],
                early_stopping_rounds=100, verbose_eval=False)
best_rounds = bst.best_iteration + 1
bst = bst[:best_rounds]  # keep only the early-stopped trees so the saved model == evaluated model
p = {k: bst.predict(dm[k]) for k in dm}
print("best rounds:", best_rounds)


def clf_metrics(y_true, p_hat, thr):
    yhat = (p_hat >= thr).astype(int)
    return {"roc_auc": roc_auc_score(y_true, p_hat), "pr_auc": average_precision_score(y_true, p_hat),
            "brier": brier_score_loss(y_true, p_hat), "f1": f1_score(y_true, yhat, zero_division=0),
            "precision": precision_score(y_true, yhat, zero_division=0),
            "recall": recall_score(y_true, yhat, zero_division=0), "base_rate": float(np.mean(y_true))}


def best_f1_threshold(y_true, p_hat):
    grid = np.linspace(0.05, 0.95, 91)
    return float(grid[int(np.argmax([f1_score(y_true, p_hat >= t, zero_division=0) for t in grid]))])


thr_dr = best_f1_threshold(y["val"], p["val"])
m_dr = {k: clf_metrics(y[k], p[k], thr_dr) for k in ("val", "test")}
print(f"F1-optimal threshold (val): {thr_dr:.2f}  ->  risk_score {thr_dr*100:.0f}")
pd.DataFrame(m_dr).T.round(4)

# %% [markdown]
# ### Rules-only baseline vs. XGBoost
# A traditional claim scrubber that hard-stops any claim with a known edit. How much better is the model?

# %%
HARD_FLAGS = ["is_pa_missing", "is_filing_late", "is_eligibility_gap", "is_invalid_icd",
              "is_modifier_missing", "is_laterality_conflict"]


def rules_flag(d):
    return ((d[HARD_FLAGS].sum(axis=1) > 0) | (d["is_dx_cpt_valid"] == 0)).astype(int).to_numpy()


cmp = []
for k, d in [("val", val), ("test", test)]:
    r = rules_flag(d)
    cmp.append({"split": k, "approach": "rules scrubber", "precision": precision_score(y[k], r),
                "recall": recall_score(y[k], r), "f1": f1_score(y[k], r), "roc_auc": np.nan})
    cmp.append({"split": k, "approach": "XGBoost", "precision": m_dr[k]["precision"], "recall": m_dr[k]["recall"],
                "f1": m_dr[k]["f1"], "roc_auc": m_dr[k]["roc_auc"]})
pd.DataFrame(cmp).round(3)

# %% [markdown]
# ### Business view: payer-rule routing on post-go-live claims
# `risk_score = 100 × P(denial)`. Each claim is routed with its payer × CPT thresholds from `payer_rules`:
# **AUTO_SUBMIT** below `auto_submit_threshold`, **BLOCK** at or above `block_threshold`, and **REVIEW** in between.

# %%
t = test.assign(risk_score=p["test"] * 100)
t["route"] = np.select([t.risk_score < t.auto_submit_threshold, t.risk_score >= t.block_threshold],
                       ["AUTO_SUBMIT", "BLOCK"], "REVIEW")
route = t.groupby("route").agg(claims=("claim_id", "size"), denial_rate=("is_denied", "mean"),
                               denied_dollars=("amount", lambda s: s[t.loc[s.index, "is_denied"] == 1].sum()))
route["share_of_claims"] = route.claims / route.claims.sum()
route["share_of_denied_$"] = route.denied_dollars / route.denied_dollars.sum()
caught = 1 - route.loc["AUTO_SUBMIT", "share_of_denied_$"] if "AUTO_SUBMIT" in route.index else 1.0
print(f"Denied dollars intercepted before submission (REVIEW + BLOCK): {caught:.1%}")
route.round(3)

# %% [markdown]
# ### Calibration and explainability
# The risk score is shown as a percentage, so it has to be calibrated. Top risk factors come from XGBoost's
# exact TreeSHAP (`pred_contribs`), summed into business-level groups.

# %%
contribs = bst.predict(dm["test"], pred_contribs=True)
names_g = [sf.feature_group(n) for n in names]
imp = pd.Series(np.abs(contribs[:, :-1]).mean(0), index=names_g).groupby(level=0).sum().sort_values()

fig, ax = plt.subplots(1, 2, figsize=(13, 4.5))
for k, c in [("val", "tab:blue"), ("test", "tab:orange")]:
    fp, mp = calibration_curve(y[k], p[k], n_bins=10, strategy="quantile")
    ax[0].plot(mp, fp, "o-", color=c, label=k)
ax[0].plot([0, 1], [0, 1], "--", color="grey", lw=1)
ax[0].set(xlabel="predicted P(denial)", ylabel="observed denial rate", title="Calibration", xscale="log", yscale="log")
ax[0].legend()
imp.plot.barh(ax=ax[1], color="tab:blue")
ax[1].set(title="Mean |SHAP| by risk-factor group (test)", xlabel="mean |contribution| (log-odds)")
plt.tight_layout()
plt.show()

top_idx = np.argsort(-p["test"])[:3]
for i, factors in zip(top_idx, sf.top_risk_factors(contribs[top_idx], spec_dr)):
    r = test.iloc[i]
    print(f"{r.claim_id}  {r.payer_id:<8} CPT {r.cpt_code} ICD {r.icd10_code:<7} risk {p['test'][i]*100:5.1f}"
          f"  actual={'DENIED ' + str(r.denial_carc) if r.is_denied else 'PAID'}")
    for f in factors:
        print(f"    +{f['impact']:.2f}  {f['label']:<45} {f['carc']:<14} fix: {f['fix']}")

# %% [markdown]
# ## 3. Prior-auth predictor (LightGBM)
# **Population:** adjudicated claims submitted *without* an authorization number.
# **Label:** denied with CARC **CO-197** (precertification/authorization absent).
#
# The model never sees `payer_rules.requires_prior_auth`. It learns each payer's PA policy from remittance
# outcomes alone. We then check how well it recovers the rules table (*policy recovery AUC*). In production
# this is how Shield spots payer policy changes before anyone updates the rules table.

# %%
def pa_pop(d):
    return d[d["has_prior_auth"] == 0]


pa = {"train": pa_pop(train), "val": pa_pop(val), "test": pa_pop(test)}
ya = {k: (d["denial_carc"] == "CO-197").astype(int).to_numpy() for k, d in pa.items()}
spec_pa = sf.fit_spec(pa["train"], "prior_auth")
Xa = {k: sf.transform(d, spec_pa) for k, d in pa.items()}

lgb_params = dict(objective="binary", learning_rate=0.05, num_leaves=15, min_data_in_leaf=20,
                  feature_fraction=0.9, bagging_fraction=0.9, bagging_freq=1, lambda_l2=1.0,
                  verbose=-1, seed=SEED, num_threads=4)
ds_tr = lgb.Dataset(Xa["train"], ya["train"], feature_name=spec_pa["feature_names"])
ds_va = lgb.Dataset(Xa["val"], ya["val"], reference=ds_tr)
lgbm = lgb.train(lgb_params, ds_tr, num_boost_round=2000, valid_sets=[ds_va],
                 callbacks=[lgb.early_stopping(100, verbose=False)])
pa_p = {k: lgbm.predict(Xa[k], num_iteration=lgbm.best_iteration) for k in Xa}
thr_pa = best_f1_threshold(ya["val"], pa_p["val"])
m_pa = {k: clf_metrics(ya[k], pa_p[k], thr_pa) for k in ("val", "test")}
for k in ("val", "test"):
    m_pa[k]["policy_recovery_auc"] = roc_auc_score(pa[k]["requires_prior_auth"], pa_p[k])
print(f"best iteration {lgbm.best_iteration}  |  threshold {thr_pa:.2f}  |  CO-197 positives: "
      + ", ".join(f"{k} {ya[k].sum()}" for k in ya))
pd.DataFrame(m_pa).T.round(4)

# %%
# Learned PA policy (mean predicted P on val+test) vs. the payer_rules table
both = pd.concat([pa["val"].assign(p=pa_p["val"]), pa["test"].assign(p=pa_p["test"])])
learned = both.pivot_table(index="payer_id", columns="cpt_code", values="p", aggfunc="mean")
rules_tbl = both.pivot_table(index="payer_id", columns="cpt_code", values="requires_prior_auth", aggfunc="max")
fig, ax = plt.subplots(figsize=(10, 4.8))
im = ax.imshow(learned.values, cmap="Blues", vmin=0, vmax=max(0.5, np.nanmax(learned.values)))
ax.set_xticks(range(len(learned.columns)), learned.columns)
ax.set_yticks(range(len(learned.index)), learned.index)
for i in range(learned.shape[0]):
    for j in range(learned.shape[1]):
        if rules_tbl.values[i, j] == 1:
            ax.text(j, i, "PA", ha="center", va="center", fontsize=8, color="darkred", fontweight="bold")
ax.set_title("LightGBM learned P(CO-197 | no auth)  —  'PA' = required in payer_rules")
fig.colorbar(im, ax=ax, shrink=0.8)
plt.tight_layout()
plt.show()

# %% [markdown]
# ## 4. Coding accuracy checker (scikit-learn + deterministic edits)
# Two layers, both packaged in one joblib artifact:
# 1. **Edits** (`shield_features.coding_rule_violations`): code master validity on the date of service,
#    the CPT↔ICD crosswalk, and RT/LT laterality. A failed edit returns **FAIL** with the reason.
# 2. **Learned risk** (one-hot → logistic regression): P(coding-related denial) from the CPT, ICD, the
#    CPT|ICD pair, the modifier, the specialty and the coder. It catches risk that passes the edits.
#    Above the warning threshold it returns **WARN**.
#
# Coding denial = CO-11 / CO-50 / CO-4, or CO-16 with RARC M76.

# %%
refs = {
    "icd": {r.code: {"billable": r.is_billable in ("1", "true", "TRUE", "True"), "description": r.description,
                     "termination_date": (r.termination_date or None)} for r in icd_ref.itertuples()},
    "cpt": {r.code: {"laterality": r.laterality_modifier_required in ("1", "true", "TRUE", "True"),
                     "description": r.description} for r in cpt_ref.itertuples()},
    "crosswalk": {f"{r.cpt_code}|{r.icd10_code}": {"is_valid": r.is_valid in ("1", "true", "TRUE", "True"),
                                                   "note": r.policy_note} for r in xwalk.itertuples()},
}
refs["icd"] = {k: {**v, "termination_date": v["termination_date"] if isinstance(v["termination_date"], str) else None}
               for k, v in refs["icd"].items()}

Xc = {k: sf.coding_frame(d) for k, d in [("train", train), ("val", val), ("test", test)]}
yc = {k: sf.coding_label(d).to_numpy() for k, d in [("train", train), ("val", val), ("test", test)]}
coding_pipe = Pipeline([
    ("prep", ColumnTransformer([
        ("cat", OneHotEncoder(handle_unknown="infrequent_if_exist", min_frequency=10), sf.CODING_CATEGORICAL),
        ("num", StandardScaler(), sf.CODING_NUMERIC),
    ])),
    ("clf", LogisticRegression(C=0.5, max_iter=5000)),
]).fit(Xc["train"], yc["train"])
pc = {k: coding_pipe.predict_proba(Xc[k])[:, 1] for k in Xc}
thr_cd = best_f1_threshold(yc["val"], pc["val"])
m_cd = {k: clf_metrics(yc[k], pc[k], thr_cd) for k in ("val", "test")}


def edit_verdict(d):
    v = [sf.coding_rule_violations(r.cpt_code, r.icd10_code, r.modifier, r.service_date.date(), refs)
         for r in d.itertuples()]
    return np.array([any(x["severity"] == "FAIL" for x in vs) for vs in v]).astype(int), v


for k, d in [("val", val), ("test", test)]:
    fail, _ = edit_verdict(d)
    combined = ((fail == 1) | (pc[k] >= thr_cd)).astype(int)
    m_cd[k].update({"edits_precision": precision_score(yc[k], fail, zero_division=0),
                    "edits_recall": recall_score(yc[k], fail, zero_division=0),
                    "combined_recall": recall_score(yc[k], combined, zero_division=0),
                    "combined_precision": precision_score(yc[k], combined, zero_division=0)})
print(f"coding-denial base rate: train {yc['train'].mean():.2%} | warn threshold {thr_cd:.2f}")
pd.DataFrame(m_cd).T.round(4)

# %%
# What the UDF will return for a few real claims (Brick 5 wraps exactly this logic)
sample = test[(test.is_invalid_icd == 1) | (test.is_dx_cpt_valid == 0) | (test.is_laterality_conflict == 1)
              | (test.cpt_code == "29881")].head(6)
_, viol = edit_verdict(sample)
for (_, r), vs, pr in zip(sample.iterrows(), viol, coding_pipe.predict_proba(sf.coding_frame(sample))[:, 1]):
    verdict = "FAIL" if any(v["severity"] == "FAIL" for v in vs) else "WARN" if vs or pr >= thr_cd else "PASS"
    print(f"{r.claim_id} {r.cpt_code} {r.icd10_code:<7} mod={r.modifier!s:<4} -> {verdict:<4} p={pr:.2f}  "
          + ("; ".join(v["reason"] for v in vs) or "-"))

# %% [markdown]
# ## 5. Save artifacts
# The formats are chosen so that loading inside the UDF doesn't depend on exact versions where possible:
# - XGBoost → native UBJSON (`.ubj`), which loads across XGBoost versions
# - LightGBM → native text model, which loads across LightGBM versions
# - scikit-learn → joblib. This one needs the same sklearn version, which the SLC pins.
#
# `shield_features.py` is copied into the model directory, so every model version carries the exact feature
# code it was trained with. `parity_sample.json` holds 200 test claims and the probabilities computed locally.
# After deployment, the UDF re-scores them inside Exasol and must reproduce the same numbers.

# %%
now = datetime.now(timezone.utc).isoformat(timespec="seconds")
bst.save_model(OUT / "denial_risk_xgb.ubj")
lgbm.save_model(str(OUT / "prior_auth_lgbm.txt"), num_iteration=lgbm.best_iteration)
joblib.dump({"pipeline": coding_pipe, "refs": refs, "warn_threshold": thr_cd,
             "categorical": sf.CODING_CATEGORICAL, "numeric": sf.CODING_NUMERIC,
             "sklearn_version": sklearn.__version__}, OUT / "coding_checker.joblib", compress=3)

spec_dr.update({"model": "denial_risk_scorer", "threshold": thr_dr, "best_rounds": best_rounds,
                "score_scale": "risk_score = 100 * P(denial)"})
spec_pa.update({"model": "prior_auth_predictor", "threshold": thr_pa, "best_iteration": lgbm.best_iteration})
(OUT / "denial_risk_spec.json").write_text(json.dumps(spec_dr, indent=1))
(OUT / "prior_auth_spec.json").write_text(json.dumps(spec_pa, indent=1))
(OUT / "shield_features.py").write_text((ROOT / "training/shield_features.py").read_text())

ps = test.sample(200, random_state=SEED)
ps_rows = json.loads(ps.assign(service_date=ps.service_date.dt.strftime("%Y-%m-%d"))
                     .to_json(orient="records", date_format="iso"))
(OUT / "parity_sample.json").write_text(json.dumps({
    "rows": ps_rows,
    "expected": {
        "denial_risk": bst.predict(xgb.DMatrix(sf.transform(ps, spec_dr), feature_names=names)).tolist(),
        "prior_auth": lgbm.predict(sf.transform(ps, spec_pa), num_iteration=lgbm.best_iteration).tolist(),
        "coding": coding_pipe.predict_proba(sf.coding_frame(ps))[:, 1].tolist(),
    }}))


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def clean(m):
    return {s: {k: round(float(v), 5) for k, v in d.items()} for s, d in m.items()}


manifest = {
    "model_version": MODEL_VERSION, "created_at": now, "bucketfs_dir": BUCKET_MODEL_DIR,
    "training_window": {"train_val": f"< {GO_LIVE.date()}", "test": f">= {GO_LIVE.date()}"},
    "rows": {"train": len(train), "val": len(val), "test": len(test)},
    "libraries": {"python": sys.version.split()[0], "xgboost": xgb.__version__, "lightgbm": lgb.__version__,
                  "scikit-learn": sklearn.__version__, "numpy": np.__version__, "pandas": pd.__version__,
                  "feature_lib": sf.FEATURE_LIB_VERSION},
    "models": {
        "denial_risk_scorer": {"file": "denial_risk_xgb.ubj", "spec": "denial_risk_spec.json",
                               "threshold": thr_dr, "metrics": clean(m_dr)},
        "prior_auth_predictor": {"file": "prior_auth_lgbm.txt", "spec": "prior_auth_spec.json",
                                 "threshold": thr_pa, "metrics": clean(m_pa)},
        "coding_accuracy_checker": {"file": "coding_checker.joblib", "warn_threshold": thr_cd,
                                    "metrics": clean(m_cd)},
    },
}
manifest["files"] = {f.name: sha256(f) for f in sorted(OUT.iterdir()) if f.name != "manifest.json"}
(OUT / "manifest.json").write_text(json.dumps(manifest, indent=1))
for f in sorted(OUT.iterdir()):
    print(f"  {f.name:<24} {f.stat().st_size/1024:8.1f} KB")

# %% [markdown]
# ## 6. Track in MLflow
# Backend: `sqlite:///mlflow.db` in the project root. (Port 5000 on macOS is taken by AirPlay Receiver.)
# Brick 8 starts the UI on the same store:
# `mlflow server --backend-store-uri sqlite:///mlflow.db --default-artifact-root ./mlartifacts --port 5001`

# %%
mlflow.set_tracking_uri(f"sqlite:///{ROOT / 'mlflow.db'}")
EXP = "claims-shield"
if mlflow.get_experiment_by_name(EXP) is None:
    mlflow.create_experiment(EXP, artifact_location=(ROOT / "mlartifacts").as_uri())
mlflow.set_experiment(EXP)

common_tags = {"model_version": MODEL_VERSION, "bucketfs_dir": BUCKET_MODEL_DIR, "go_live": str(GO_LIVE.date())}


def log_metrics(m):
    for split, d in m.items():
        mlflow.log_metrics({f"{split}_{k}": float(v) for k, v in d.items()})


with mlflow.start_run(run_name=f"denial_risk_xgb_{MODEL_VERSION}") as run_dr:
    mlflow.set_tags({**common_tags, "udf": "denial_risk_scorer"})
    mlflow.log_params({**{k: v for k, v in xgb_params.items() if k != "eval_metric"},
                       "best_rounds": best_rounds, "n_features": len(names), "threshold": thr_dr})
    log_metrics(m_dr)
    mlflow.xgboost.log_model(bst, name="model", registered_model_name="claims_shield_denial_risk")
    mlflow.log_artifact(str(OUT / "denial_risk_spec.json"))

with mlflow.start_run(run_name=f"prior_auth_lgbm_{MODEL_VERSION}") as run_pa:
    mlflow.set_tags({**common_tags, "udf": "prior_auth_predictor"})
    mlflow.log_params({**lgb_params, "best_iteration": lgbm.best_iteration, "threshold": thr_pa})
    log_metrics(m_pa)
    mlflow.lightgbm.log_model(lgbm, name="model", registered_model_name="claims_shield_prior_auth")
    mlflow.log_artifact(str(OUT / "prior_auth_spec.json"))

with mlflow.start_run(run_name=f"coding_checker_sklearn_{MODEL_VERSION}") as run_cd:
    mlflow.set_tags({**common_tags, "udf": "coding_accuracy_checker"})
    mlflow.log_params({"C": 0.5, "min_frequency": 10, "warn_threshold": thr_cd})
    log_metrics(m_cd)
    mlflow.sklearn.log_model(coding_pipe, name="model", registered_model_name="claims_shield_coding_checker")
    mlflow.log_artifact(str(OUT / "manifest.json"))

print("MLflow runs:", run_dr.info.run_id, run_pa.info.run_id, run_cd.info.run_id)

# %% [markdown]
# ## 7. Deploy to BucketFS and verify parity inside Exasol
# `deploy_models.sh` copies `models/v1/` to `/buckets/bfsdefault/default/claims_shield/models/v1/`.
# A PYSHIELD UDF then loads all three artifacts **inside the database**, imports the shipped
# `shield_features.py`, re-scores the 200 parity claims, and reports the largest difference from the
# notebook's predictions.

# %%
subprocess.run(["bash", str(ROOT / "training/deploy_models.sh"), MODEL_VERSION], check=True)

conn.execute(f"""
CREATE OR REPLACE PYSHIELD SCALAR SCRIPT shield_model_parity_check(model_version VARCHAR(20))
RETURNS VARCHAR(4000) AS
import json, sys
def run(ctx):
    d = "/buckets/bfsdefault/default/claims_shield/models/" + ctx.model_version
    sys.path.insert(0, d)
    import numpy as np, pandas as pd, xgboost as xgb, lightgbm as lgb, joblib
    import shield_features as sf
    ps = json.load(open(d + "/parity_sample.json"))
    df = pd.DataFrame(ps["rows"])
    spec_dr = json.load(open(d + "/denial_risk_spec.json"))
    spec_pa = json.load(open(d + "/prior_auth_spec.json"))
    bst = xgb.Booster(); bst.load_model(d + "/denial_risk_xgb.ubj")
    lgbm = lgb.Booster(model_file=d + "/prior_auth_lgbm.txt")
    cc = joblib.load(d + "/coding_checker.joblib")
    got = {{
        "denial_risk": bst.predict(xgb.DMatrix(sf.transform(df, spec_dr), feature_names=spec_dr["feature_names"])),
        "prior_auth": lgbm.predict(sf.transform(df, spec_pa)),
        "coding": cc["pipeline"].predict_proba(sf.coding_frame(df))[:, 1],
    }}
    return json.dumps({{k: float(np.max(np.abs(np.asarray(ps["expected"][k]) - got[k]))) for k in got}})
/
""")
parity = json.loads(conn.execute("SELECT shield_model_parity_check({v})", {"v": MODEL_VERSION}).fetchval())
print("max |in-DB - notebook| per model:", parity)
assert all(v < 1e-5 for v in parity.values()), "train/serve parity FAILED"
print("Parity OK - models produce identical predictions inside Exasol.")
conn.close()

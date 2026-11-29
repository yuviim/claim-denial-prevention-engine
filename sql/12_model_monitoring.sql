-- =====================================================================================
-- Claims Shield — model monitoring (Screen 7 Model Health)
--
-- MODEL_INFO()      : what is ACTUALLY deployed - reads BucketFS models/CURRENT + that version's manifest
--                     (training metrics, thresholds, file SHA-256s) from inside the database.
-- FEATURE_DRIFT(...): SET UDF, one group per feature (streamed in chunks, uniform sample <= 500K rows so
--                     memory is flat at any volume). Population Stability Index between a baseline
--                     segment (training window) and a current segment. Numeric features are binned on
--                     baseline deciles; categorical features use their categories (rare ones -> other).
--                     PSI < 0.10 stable · 0.10-0.25 moderate shift · > 0.25 significant shift.
-- =====================================================================================
OPEN SCHEMA STARTER_KIT;

CREATE OR REPLACE PYSHIELD SCALAR SCRIPT MODEL_INFO() RETURNS VARCHAR(2000000) AS
import json
MODELS = "/buckets/bfsdefault/default/claims_shield/models"

def run(ctx):
    version = open(MODELS + "/CURRENT").read().strip()
    manifest = json.load(open("%s/%s/manifest.json" % (MODELS, version)))
    manifest["current"] = version
    return json.dumps(manifest)
/

CREATE OR REPLACE PYSHIELD SET SCRIPT FEATURE_DRIFT(
    feature    VARCHAR(60),
    kind       VARCHAR(4),      -- NUM | CAT
    segment    VARCHAR(10),     -- BASELINE | CURRENT
    num_value  DOUBLE,
    cat_value  VARCHAR(100)
)
EMITS (feature VARCHAR(60), kind VARCHAR(4), psi DOUBLE, baseline_n DECIMAL(18,0), current_n DECIMAL(18,0),
       baseline_mean DOUBLE, current_mean DOUBLE, bins VARCHAR(20000)) AS
import json
import numpy as np

import pandas as pd

EPS = 1e-4
SAMPLE_CAP = 500000      # rows kept per feature; PSI on a uniform sample of this size is accurate to ~1e-3
CHUNK = 50000


def run(ctx):
    # Stream the group in chunks and keep a uniform Bernoulli sample: memory stays flat at any data volume
    # (loading 10M rows x 13 features into pandas at once exhausts a small VM).
    total = ctx.size()
    rate = min(1.0, SAMPLE_CAP / float(max(total, 1)))
    rng = np.random.default_rng(42)
    parts = []
    while True:
        chunk = ctx.get_dataframe(num_rows=CHUNK)
        if chunk is None or len(chunk) == 0:
            break
        if rate < 1.0:
            chunk = chunk[rng.random(len(chunk)) < rate]
        parts.append(chunk)
    if not parts:
        return
    df = pd.concat(parts, ignore_index=True)
    df.columns = [c.lower() for c in df.columns]
    feature, kind = df["feature"].iloc[0], df["kind"].iloc[0]
    base, cur = df[df["segment"] == "BASELINE"], df[df["segment"] == "CURRENT"]
    if len(base) == 0 or len(cur) == 0:
        return
    if kind == "NUM":
        b = base["num_value"].astype(float).to_numpy()
        c = cur["num_value"].astype(float).to_numpy()
        b_ok, c_ok = b[~np.isnan(b)], c[~np.isnan(c)]
        edges = np.unique(np.quantile(b_ok, np.linspace(0, 1, 11))) if len(b_ok) else np.array([0.0])
        inner = edges[1:-1]
        def hist(x, x_ok):
            counts = np.bincount(np.searchsorted(inner, x_ok, side="right"), minlength=len(inner) + 1).astype(float)
            counts = np.append(counts, float(np.isnan(x).sum()))          # missing as its own bin
            return counts
        hb, hc = hist(b, b_ok), hist(c, c_ok)
        labels = (["<= %.4g" % inner[0]] if len(inner) else []) + \
                 ["%.4g - %.4g" % (inner[i], inner[i + 1]) for i in range(len(inner) - 1)] + \
                 ([("> %.4g" % inner[-1])] if len(inner) else ["all"]) + ["missing"]
        b_mean = float(np.nanmean(b)) if len(b_ok) else None
        c_mean = float(np.nanmean(c)) if len(c_ok) else None
    else:
        b = base["cat_value"].fillna("(missing)").astype(str)
        c = cur["cat_value"].fillna("(missing)").astype(str)
        share = b.value_counts(normalize=True)
        keep = list(share[share >= 0.01].index)
        b = b.where(b.isin(keep), "(other)")
        c = c.where(c.isin(keep), "(other)")
        labels = sorted(set(b) | set(c))
        hb = np.array([float((b == l).sum()) for l in labels])
        hc = np.array([float((c == l).sum()) for l in labels])
        b_mean = c_mean = None
    pb = hb / max(hb.sum(), 1)
    pc = hc / max(hc.sum(), 1)
    contrib = (pc - pb) * np.log((pc + EPS) / (pb + EPS))
    bins = [{"bin": l, "baseline": round(float(x), 5), "current": round(float(y), 5), "psi": round(float(z), 5)}
            for l, x, y, z in zip(labels, pb, pc, contrib) if x > 0 or y > 0]
    ctx.emit(feature, kind, float(contrib.sum()), int(len(base)), int(len(cur)), b_mean, c_mean, json.dumps(bins))
/

"""
Claims Shield — shared feature engineering.

This ONE module is used by the training notebook AND (copied into BucketFS next to the
model files) by the PYSHIELD UDFs. Train/serve parity is therefore guaranteed by
construction: the UDF calls exactly the same `transform()` the model was trained on.

Dependencies: numpy + pandas only (both in the SLC). No sklearn here on purpose.
Input: a DataFrame with claim_features_v columns (lower-case names).
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

FEATURE_LIB_VERSION = "1.1"  # 1.1: transform_one, coding_derived_flags (additive; transform unchanged)

# --------------------------------------------------------------------------------------
# Feature sets
# --------------------------------------------------------------------------------------
FEATURE_SETS = {
    # XGBoost denial-risk model. provider_denial_rate_12m / payer_avg_denial_rate from the
    # view are deliberately NOT used: they are computed over outcomes (label leakage).
    # Provider history is target-encoded from the TRAINING window only instead.
    "denial_risk": {
        "numeric": [
            "days_to_submit", "days_left_to_filing_limit", "is_filing_late", "filing_limit_days",
            "requires_prior_auth", "has_prior_auth", "is_pa_missing",
            "is_dx_cpt_valid", "is_invalid_icd", "laterality_required", "is_modifier_missing",
            "is_laterality_conflict", "is_em_level5", "is_low_value_procedure",
            "is_eligibility_gap", "copay", "deductible_remaining",
            "coder_years_experience", "coder_error_rate",
            "log_amount", "is_high_dollar", "units", "patient_age",
        ],
        "categorical": ["payer_id", "payer_type", "cpt_code", "specialty", "plan_type",
                        "place_of_service", "coder_credential"],
        "target_encode": ["provider_id"],
    },
    # LightGBM prior-auth model: learns payer PA policy from 835 remittance history.
    # requires_prior_auth (the rules table) is excluded on purpose - the model must
    # recover the policy from outcomes, so it can catch payer policy changes the
    # rules table doesn't know about yet.
    "prior_auth": {
        "numeric": ["log_amount", "is_high_dollar", "units", "patient_age"],
        "categorical": ["payer_id", "payer_type", "cpt_code", "plan_type", "place_of_service", "specialty"],
        "target_encode": [],
    },
}

OTHER = "__OTHER__"
MIN_CATEGORY_COUNT = 20
TE_SMOOTHING = 30  # Bayesian smoothing strength for target encoding

# --------------------------------------------------------------------------------------
# Explanation groups (SHAP contributions of related features are summed per group)
# --------------------------------------------------------------------------------------
GROUP_OF = {
    "requires_prior_auth": "prior_auth", "has_prior_auth": "prior_auth", "is_pa_missing": "prior_auth",
    "days_to_submit": "timely_filing", "days_left_to_filing_limit": "timely_filing",
    "is_filing_late": "timely_filing", "filing_limit_days": "timely_filing",
    "is_dx_cpt_valid": "dx_cpt_mismatch", "is_low_value_procedure": "medical_necessity",
    "is_invalid_icd": "invalid_icd",
    "laterality_required": "modifier", "is_modifier_missing": "modifier", "is_laterality_conflict": "modifier",
    "is_eligibility_gap": "eligibility", "copay": "eligibility", "deductible_remaining": "eligibility",
    "plan_type": "eligibility",
    "is_em_level5": "em_level",
    "coder_years_experience": "coder", "coder_error_rate": "coder", "coder_credential": "coder",
    "provider_id_te": "provider_history", "specialty": "provider_history",
    "payer_id": "payer", "payer_type": "payer",
    "cpt_code": "procedure", "log_amount": "procedure", "is_high_dollar": "procedure",
    "units": "procedure", "place_of_service": "procedure",
    "patient_age": "patient",
}

GROUP_INFO = {
    "prior_auth":        ("Prior authorization missing", "CO-197",
                          "Obtain the payer authorization (X12 278) and add the auth number (REF*G1) before submitting"),
    "timely_filing":     ("Timely filing risk", "CO-29",
                          "Submit immediately; if past the limit, attach proof of timely filing or a payer delay exception"),
    "dx_cpt_mismatch":   ("Diagnosis does not support procedure", "CO-11 / CO-50",
                          "Review documentation; code the diagnosis that establishes medical necessity for this CPT"),
    "medical_necessity": ("Medical-necessity policy risk", "CO-50",
                          "Attach clinical notes / conservative-therapy history per payer medical policy"),
    "invalid_icd":       ("Invalid or deleted ICD-10-CM code", "CO-16 / M76",
                          "Replace with a valid, billable code at the highest specificity (e.g. M54.5 -> M54.50)"),
    "modifier":          ("Laterality modifier missing or conflicting", "CO-4",
                          "Append RT/LT matching the diagnosis laterality"),
    "eligibility":       ("Coverage not active for this payer on DOS", "CO-27 / N30",
                          "Run a 270/271 eligibility check; bill the payer that was active on the date of service"),
    "em_level":          ("E/M level 5 audit exposure", "CO-50",
                          "Confirm high-complexity MDM or total time is documented for 99215"),
    "coder":             ("Coder accuracy history", "-",
                          "Route to a senior coder (CPC/CCS) for second-level review"),
    "provider_history":  ("Provider denial history", "-",
                          "Check provider-specific documentation gaps before submission"),
    "payer":             ("Payer-specific denial pattern", "-",
                          "Review this payer's current policy bulletin for the service"),
    "procedure":         ("Procedure / charge profile", "-",
                          "High-dollar or high-scrutiny service; verify documentation completeness"),
    "patient":           ("Patient demographics", "-", "No action"),
}

_SAFE = re.compile(r"[^0-9A-Za-z_.]+")


def _col(prefix: str, value: str) -> str:
    """Feature name safe for XGBoost and LightGBM (no JSON-special chars / spaces)."""
    return f"{prefix}__{_SAFE.sub('_', value)}"


def _norm(v):
    """Categorical value -> stripped string, or None if missing."""
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    s = str(v).strip()
    return s if s else None


def _num(v) -> float:
    """Numeric value -> float, NaN if missing/unparseable (mirrors pd.to_numeric(errors='coerce'))."""
    if v is None:
        return np.nan
    try:
        return float(v)
    except (TypeError, ValueError):
        return np.nan


def _as_str(series: pd.Series) -> pd.Series:
    """Normalize categorical values to stripped strings, keeping missing as None."""
    return series.map(_norm)


# --------------------------------------------------------------------------------------
# Fit / transform
# --------------------------------------------------------------------------------------
def fit_spec(train: pd.DataFrame, feature_set: str, label: str | None = None) -> dict:
    """Learn vocabularies (and target encodings) from the TRAINING split only."""
    fs = FEATURE_SETS[feature_set]
    spec = {"feature_set": feature_set, "lib_version": FEATURE_LIB_VERSION,
            "numeric": list(fs["numeric"]), "categorical": {}, "target_encode": {}}
    for c in fs["categorical"]:
        counts = _as_str(train[c]).value_counts()
        spec["categorical"][c] = sorted(counts[counts >= MIN_CATEGORY_COUNT].index.tolist())
    for c in fs["target_encode"]:
        if label is None:
            raise ValueError("target encoding needs a label")
        prior = float(train[label].mean())
        g = train.groupby(_as_str(train[c]))[label].agg(["sum", "count"])
        enc = (g["sum"] + TE_SMOOTHING * prior) / (g["count"] + TE_SMOOTHING)
        spec["target_encode"][c] = {"prior": prior, "map": {k: round(float(v), 6) for k, v in enc.items()}}
    spec["feature_names"] = feature_names(spec)
    return spec


def feature_names(spec: dict) -> list[str]:
    names = list(spec["numeric"])
    names += [f"{c}_te" for c in spec["target_encode"]]
    for c, vocab in spec["categorical"].items():
        names += [_col(c, v) for v in vocab] + [_col(c, OTHER)]
    return names


def transform(df: pd.DataFrame, spec: dict) -> np.ndarray:
    """DataFrame -> float32 matrix in spec['feature_names'] order. NaN = missing (trees handle it)."""
    n = len(df)
    cols = []
    for c in spec["numeric"]:
        cols.append(pd.to_numeric(df[c], errors="coerce").to_numpy(dtype=np.float64))
    for c, te in spec["target_encode"].items():
        vals = _as_str(df[c])
        cols.append(vals.map(lambda v: te["map"].get(v, te["prior"]) if v is not None else te["prior"])
                    .to_numpy(dtype=np.float64))
    for c, vocab in spec["categorical"].items():
        vals = _as_str(df[c]).to_numpy(dtype=object)
        known = set(vocab)
        for v in vocab:
            cols.append((vals == v).astype(np.float64))
        cols.append(np.array([x is not None and x not in known for x in vals], dtype=np.float64))
    X = np.column_stack(cols) if cols else np.empty((n, 0))
    return X.astype(np.float32)


def transform_one(rec: dict, spec: dict) -> np.ndarray:
    """
    Single-record fast path for SCALAR UDFs (no pandas): returns a (1, F) float32 matrix
    identical to transform(pd.DataFrame([rec]), spec). ~20x faster per row.
    """
    vec = [_num(rec.get(c)) for c in spec["numeric"]]
    for c, te in spec["target_encode"].items():
        v = _norm(rec.get(c))
        vec.append(te["map"].get(v, te["prior"]) if v is not None else te["prior"])
    for c, vocab in spec["categorical"].items():
        v = _norm(rec.get(c))
        vec.extend(1.0 if v == w else 0.0 for w in vocab)
        vec.append(1.0 if (v is not None and v not in vocab) else 0.0)
    return np.asarray(vec, dtype=np.float32).reshape(1, -1)


def feature_group(name: str) -> str:
    base = name.split("__", 1)[0]
    return GROUP_OF.get(base, GROUP_OF.get(name, base))


def top_risk_factors(contribs: np.ndarray, spec: dict, k: int = 3) -> list[list[dict]]:
    """
    XGBoost pred_contribs (n, F+1; last col = bias, log-odds units) -> per row the top-k
    groups that INCREASE denial risk, with human label, likely CARC and remediation.
    """
    names = spec["feature_names"]
    groups = sorted({feature_group(n) for n in names})
    gidx = {g: i for i, g in enumerate(groups)}
    G = np.zeros((len(names), len(groups)))
    for j, n in enumerate(names):
        G[j, gidx[feature_group(n)]] = 1.0
    agg = contribs[:, :-1] @ G  # (n, groups)
    out = []
    for row in agg:
        order = np.argsort(-row)
        items = []
        for gi in order[:k]:
            if row[gi] <= 0.05:  # only factors that materially push risk up
                break
            label, carc, fix = GROUP_INFO.get(groups[gi], (groups[gi], "-", ""))
            items.append({"factor": groups[gi], "label": label, "carc": carc,
                          "impact": round(float(row[gi]), 3), "fix": fix})
        out.append(items)
    return out


# --------------------------------------------------------------------------------------
# Coding accuracy (scikit-learn model input + deterministic rules)
# --------------------------------------------------------------------------------------
CODING_CATEGORICAL = ["cpt_code", "icd10_code", "cpt_icd_pair", "modifier_filled", "specialty", "coder_credential"]
CODING_NUMERIC = ["coder_error_rate", "coder_years_experience", "laterality_required",
                  "is_modifier_missing", "is_laterality_conflict"]
CODING_DENIAL_CARCS = {"CO-11", "CO-50", "CO-4"}


def coding_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Input frame for the sklearn coding pipeline."""
    out = pd.DataFrame(index=df.index)
    cpt, icd, mod = _as_str(df["cpt_code"]), _as_str(df["icd10_code"]), _as_str(df["modifier"])
    out["cpt_code"] = cpt.fillna("NONE")
    out["icd10_code"] = icd.fillna("NONE")
    out["cpt_icd_pair"] = out["cpt_code"] + "|" + out["icd10_code"]
    out["modifier_filled"] = mod.fillna("NONE")
    out["specialty"] = _as_str(df["specialty"]).fillna("NONE")
    out["coder_credential"] = _as_str(df["coder_credential"]).fillna("NONE")
    for c in CODING_NUMERIC:
        out[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0)
    return out


def coding_derived_flags(cpt, icd, modifier, refs: dict) -> dict:
    """
    Recompute the claim_features_v laterality flags from raw codes, with SQL semantics:
      laterality_required    = code_reference.laterality_modifier_required
      is_modifier_missing    = required AND modifier IS NULL
      is_laterality_conflict = required AND icd LIKE 'M17.1_' AND modifier <> DECODE(6th char,'1','RT','2','LT')
                               (NULL modifier / other 6th char -> comparison is NULL -> 0)
    """
    cpt, icd, mod = _norm(cpt), _norm(icd), _norm(modifier)
    cp = refs["cpt"].get(cpt)
    req = bool(cp and cp["laterality"])
    expected = {"1": "RT", "2": "LT"}.get(icd[5]) if icd and re.fullmatch(r"M17\.1.", icd) else None
    return {
        "laterality_required": 1.0 if req else 0.0,
        "is_modifier_missing": 1.0 if (req and mod is None) else 0.0,
        "is_laterality_conflict": 1.0 if (req and expected is not None and mod is not None and mod != expected) else 0.0,
    }


def coding_label(df: pd.DataFrame) -> pd.Series:
    """1 = denied for a coding reason: CO-11/CO-50/CO-4, or CO-16 with RARC M76 (invalid dx)."""
    carc = _as_str(df["denial_carc"])
    rarc = _as_str(df["rarc_code"]) if "rarc_code" in df else pd.Series(None, index=df.index)
    return (carc.isin(CODING_DENIAL_CARCS) | ((carc == "CO-16") & (rarc == "M76"))).astype(int)


def coding_rule_violations(cpt, icd, modifier, service_date, refs: dict) -> list[dict]:
    """
    Deterministic edits (NCCI/LCD-style). refs = {"icd": {...}, "cpt": {...}, "crosswalk": {...}}
    Returns [{"rule", "severity": FAIL|WARN, "reason"}].
    """
    out = []
    cpt, icd = (str(cpt).strip() if cpt else None), (str(icd).strip() if icd else None)
    modifier = str(modifier).strip() if modifier not in (None, "") and not (
        isinstance(modifier, float) and np.isnan(modifier)) else None
    dos = str(service_date)[:10] if service_date is not None else None

    ic = refs["icd"].get(icd)
    invalid_icd = False
    if ic is None:
        out.append({"rule": "UNKNOWN_ICD", "severity": "FAIL",
                    "reason": f"ICD-10-CM {icd} not found in code master"})
        invalid_icd = True
    elif not ic["billable"] or (ic["termination_date"] and dos and dos > ic["termination_date"]):
        out.append({"rule": "INVALID_ICD", "severity": "FAIL",
                    "reason": f"{icd} is deleted/non-billable on DOS {dos}: {ic['description']}"})
        invalid_icd = True

    cp = refs["cpt"].get(cpt)
    if cp is None:
        out.append({"rule": "UNKNOWN_CPT", "severity": "FAIL", "reason": f"CPT {cpt} not found in code master"})
    if not invalid_icd and cp is not None:
        pair = refs["crosswalk"].get(f"{cpt}|{icd}")
        if pair is None or not pair["is_valid"]:
            note = pair["note"] if pair else "Pair not in crosswalk"
            out.append({"rule": "DX_CPT_MISMATCH", "severity": "FAIL", "reason": f"{cpt} + {icd}: {note}"})
        elif cpt == "29881" and icd.startswith("M17."):
            out.append({"rule": "MEDICAL_NECESSITY_RISK", "severity": "WARN", "reason": pair["note"]})

    if cp is not None and cp["laterality"]:
        if modifier is None:
            out.append({"rule": "MODIFIER_MISSING", "severity": "FAIL",
                        "reason": f"CPT {cpt} requires an RT/LT laterality modifier"})
        elif icd and re.fullmatch(r"M17\.1[12]", icd):
            expected = "RT" if icd.endswith("1") else "LT"
            if modifier != expected:
                out.append({"rule": "LATERALITY_CONFLICT", "severity": "FAIL",
                            "reason": f"Modifier {modifier} conflicts with {icd} (expects {expected})"})
    return out

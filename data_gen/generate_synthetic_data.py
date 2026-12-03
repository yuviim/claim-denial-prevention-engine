#!/usr/bin/env python3
"""
Claims Shield — Brick 1: synthetic healthcare claims dataset generator.

Produces CSVs (no header-less surprises: every file has a header row) for the
Exasol STARTER_KIT schema:

    payers.csv, payer_rules.csv, providers.csv, coders.csv, patients.csv,
    eligibility.csv, claims.csv, denial_history.csv,
    code_reference.csv, cpt_icd_crosswalk.csv

Design: denials are NOT random labels. Each claim carries latent, *observable*
risk factors (missing prior auth, ICD-CPT mismatch, truncated/deleted ICD-10
code, missing/wrong laterality modifier, late filing, eligibility gap, low-value
procedure, weak coder). Denial probability is a logistic function of those
factors plus a payer-specific intercept that is calibrated by bisection so each
payer lands on its target denial rate (SUMMIT ~12% ... Pacifica ~4%). That gives the
XGBoost / LightGBM / scikit-learn models in Brick 4 real signal to learn, and
the CARC/RARC codes on each denial are consistent with the factor that caused it.

A "Claims Shield go-live" date splits history into pre/post periods. After
go-live, preventable factors are caught pre-submission (prevalence x0.15), which
produces the pre/post story on the Denial Analytics screen. PENDING claims (the
Pre-Submit Scoring Queue) keep pre-go-live prevalence: Shield hasn't scored them yet.

Usage:
    python generate_synthetic_data.py --out ../data --seed 42
    python generate_synthetic_data.py --claims 50000 --as-of 2026-11-29
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

# --------------------------------------------------------------------------------------
# Reference data
# --------------------------------------------------------------------------------------

# payer_id, name, payer_type, filing_limit_days, appeal_window_days,
#   target_denial_rate (pre go-live), allowed_ratio (allowed $ / billed $), volume share, plan types
PAYERS = [
    ("SUMMIT",      "Summit Health Plan",          "COMMERCIAL",   90, 180, 0.120, 0.46, 0.18, ["PPO", "HMO", "EPO", "HDHP"]),
    ("NORTHBRIDGE",    "Northbridge Health",                     "COMMERCIAL",  120, 180, 0.090, 0.50, 0.12, ["PPO", "HMO", "HDHP"]),
    ("KEYSTONE",    "Keystone Care",                     "COMMERCIAL",   90, 180, 0.085, 0.49, 0.09, ["PPO", "EPO", "HDHP"]),
    ("BLUERIVER",     "BlueRiver Health Plan",    "COMMERCIAL",  180, 180, 0.075, 0.52, 0.14, ["PPO", "HMO", "POS", "HDHP"]),
    ("HARBORVIEW",   "Harborview Health",                    "MEDICARE_ADVANTAGE", 180, 60, 0.095, 0.40, 0.08, ["MEDICARE_ADVANTAGE_HMO", "MEDICARE_ADVANTAGE_PPO"]),
    ("PACIFICA",   "Pacifica Health",         "INTEGRATED",   90, 180, 0.040, 0.55, 0.07, ["HMO"]),
    ("CRESTLINE",   "Crestline Health",                    "COMMERCIAL",   90, 180, 0.085, 0.50, 0.09, ["PPO", "HMO", "HDHP"]),
    ("MERIDIAN",   "Meridian Community Health",         "MEDICAID_MCO", 120,  90, 0.105, 0.32, 0.06, ["MEDICAID_MCO", "MARKETPLACE"]),
    ("LAKESHORE",  "Lakeshore Health",        "MEDICAID_MCO",  90,  90, 0.100, 0.33, 0.06, ["MEDICAID_MCO", "MARKETPLACE"]),
    ("MEDICARE", "Medicare Part B (FFS, demo)", "MEDICARE_FFS", 365, 120, 0.070, 0.38, 0.11, ["MEDICARE_PART_B"]),
]
PAYER_IDS = [p[0] for p in PAYERS]
PAYER = {p[0]: dict(zip(
    ["payer_id", "name", "payer_type", "filing_limit_days", "appeal_window_days",
     "target_denial_rate", "allowed_ratio", "share", "plan_types"], p)) for p in PAYERS}

# CPT: description, base billed charge (USD), place of service options, laterality modifier required
CPT = {
    "99213": ("Office/outpatient visit, established patient, low MDM",              150,   ["11"], False),
    "99214": ("Office/outpatient visit, established patient, moderate MDM",         225,   ["11"], False),
    "99215": ("Office/outpatient visit, established patient, high MDM",             310,   ["11"], False),
    "73721": ("MRI any joint of lower extremity, without contrast",                 1250,  ["22", "11"], True),
    "71046": ("Radiologic examination, chest; 2 views",                             145,   ["22", "11"], False),
    "36415": ("Collection of venous blood by venipuncture",                         22,    ["81", "11"], False),
    "80053": ("Comprehensive metabolic panel",                                      65,    ["81", "11"], False),
    "27447": ("Arthroplasty, knee, condyle and plateau; medial and lateral (TKA)",  36000, ["21", "22"], True),
    "29881": ("Arthroscopy, knee, surgical; with meniscectomy, medial OR lateral",  9200,  ["24", "22"], True),
}

# ICD-10-CM: description, effective_date, termination_date (None = active), billable
ICD = {
    "M54.50": ("Low back pain, unspecified",                                         "2021-10-01", None, True),
    "M54.5":  ("Low back pain (DELETED FY2022 - use M54.50/M54.51/M54.59)",         "2015-10-01", "2021-09-30", False),
    "J06.9":  ("Acute upper respiratory infection, unspecified",                    "2015-10-01", None, True),
    "E11.9":  ("Type 2 diabetes mellitus without complications",                    "2015-10-01", None, True),
    "I10":    ("Essential (primary) hypertension",                                  "2015-10-01", None, True),
    "M17.11": ("Unilateral primary osteoarthritis, right knee",                     "2015-10-01", None, True),
    "M17.12": ("Unilateral primary osteoarthritis, left knee",                      "2015-10-01", None, True),
    "K21.00": ("GERD with esophagitis, without bleeding",                           "2020-10-01", None, True),
    "K21.0":  ("GERD with esophagitis (NON-BILLABLE header since FY2021 - use K21.00/K21.01)", "2015-10-01", "2020-09-30", False),
    "Z00.00": ("Encounter for general adult medical exam without abnormal findings", "2015-10-01", None, True),
}
BILLABLE_ICD = [c for c, v in ICD.items() if v[3]]
# Valid billable code -> legacy/truncated code a weak coder (or stale charge master) submits instead
LEGACY_ICD = {"M54.50": "M54.5", "K21.00": "K21.0"}

# Medically consistent CPT <-> ICD-10 pairs (simplified LCD/NCD-style crosswalk)
ALL_EM_DX = {"M54.50", "J06.9", "E11.9", "I10", "M17.11", "M17.12", "K21.00"}
VALID_PAIRS = {
    "99213": ALL_EM_DX,
    "99214": ALL_EM_DX,
    "99215": {"E11.9", "I10", "M17.11", "M17.12", "K21.00", "M54.50"},  # level-5 for a cold (J06.9) = upcoding
    "73721": {"M17.11", "M17.12"},
    "71046": {"J06.9", "I10"},
    "36415": {"E11.9", "I10", "Z00.00", "K21.00", "M17.11", "M17.12"},
    "80053": {"E11.9", "I10", "Z00.00", "K21.00"},
    "27447": {"M17.11", "M17.12"},
    "29881": {"M17.11", "M17.12"},  # payable, but arthroscopy for OA is a classic medical-necessity denial
}
CROSSWALK_NOTES = {
    ("99215", "J06.9"): "E/M level 5 not supported by uncomplicated URI - upcoding risk",
    ("29881", "M17.11"): "Valid pair, but arthroscopic meniscectomy for OA frequently fails medical necessity (AAOS)",
    ("29881", "M17.12"): "Valid pair, but arthroscopic meniscectomy for OA frequently fails medical necessity (AAOS)",
    ("73721", "M54.50"): "Lumbar pain does not support lower-extremity MRI - use 72148",
    ("99213", "Z00.00"): "Preventive dx with problem E/M - bill 99395/99396 or append modifier 25",
    ("99214", "Z00.00"): "Preventive dx with problem E/M - bill 99395/99396 or append modifier 25",
}

# Specialty: (provider count, NUCC taxonomy, CPT mix, ICD mix)
SPECIALTIES = {
    "Family Medicine":       (110, "207Q00000X",
                              {"99213": .40, "99214": .30, "99215": .05, "36415": .15, "80053": .10},
                              {"I10": .22, "E11.9": .18, "J06.9": .18, "M54.50": .16, "K21.00": .06, "Z00.00": .12, "M17.11": .04, "M17.12": .04}),
    "Internal Medicine":     (90, "207R00000X",
                              {"99213": .30, "99214": .35, "99215": .10, "36415": .12, "80053": .13},
                              {"I10": .26, "E11.9": .24, "J06.9": .10, "M54.50": .10, "K21.00": .10, "Z00.00": .12, "M17.11": .04, "M17.12": .04}),
    "Orthopedic Surgery":    (60, "207X00000X",
                              {"99213": .30, "99214": .30, "99215": .05, "27447": .15, "29881": .20},
                              {"M17.11": .42, "M17.12": .38, "M54.50": .20}),
    "Diagnostic Radiology":  (50, "2085R0202X",
                              {"73721": .45, "71046": .55},
                              {"M17.11": .25, "M17.12": .22, "J06.9": .33, "I10": .20}),
    "Cardiovascular Disease": (50, "207RC0000X",
                              {"99214": .40, "99215": .20, "71046": .20, "80053": .20},
                              {"I10": .65, "E11.9": .30, "J06.9": .05}),
    "Gastroenterology":      (40, "207RG0100X",
                              {"99213": .35, "99214": .40, "99215": .10, "80053": .15},
                              {"K21.00": .75, "E11.9": .10, "I10": .10, "M54.50": .05}),
    "Clinical Pathology / Lab": (40, "207ZP0102X",
                              {"36415": .45, "80053": .55},
                              {"E11.9": .30, "I10": .30, "Z00.00": .30, "K21.00": .10}),
    "Pulmonary Disease":     (60, "207RP1001X",
                              {"99213": .35, "99214": .40, "99215": .10, "71046": .15},
                              {"J06.9": .55, "I10": .25, "E11.9": .20}),
}

# Factor -> logit weight. Large weights = near-deterministic denial drivers.
W = {
    "pa_missing": 4.6, "dx_mismatch": 3.6, "invalid_dx": 4.2, "modifier_error": 3.4,
    "filing_late": 7.0, "eligibility_gap": 5.5, "low_value_procedure": 1.8,
    "em_level5": 0.5, "high_dollar": 0.35, "coder_err": 14.0,  # applied to (coder_err - 0.035)
}
BASELINE_REASON_WEIGHT = 0.9  # pull toward "unexplained" denial reasons when factors are weak

# CARC/RARC per factor. dx_mismatch splits CO-50 (medical necessity) / CO-11 (dx inconsistent w/ procedure).
WIN_RATE = {"CO-16": .72, "CO-4": .68, "CO-11": .55, "CO-50": .48, "CO-197": .42, "CO-27": .20, "CO-29": .08}
APPEAL_PROPENSITY = {"CO-16": .70, "CO-4": .55, "CO-11": .55, "CO-50": .60, "CO-197": .55, "CO-27": .25, "CO-29": .15}

FIRST = ["James", "Mary", "Robert", "Patricia", "John", "Jennifer", "Michael", "Linda", "David", "Elizabeth",
         "William", "Barbara", "Richard", "Susan", "Joseph", "Jessica", "Thomas", "Sarah", "Priya", "Arjun",
         "Wei", "Mei", "Carlos", "Maria", "Ahmed", "Fatima", "Kenji", "Yuki", "Olga", "Ivan", "Aisha", "Omar",
         "Grace", "Daniel", "Sofia", "Lucas", "Emma", "Noah", "Ava", "Liam", "Ananya", "Rohan", "Chloe", "Ethan"]
LAST = ["Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis", "Rodriguez", "Martinez",
        "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson", "Thomas", "Taylor", "Moore", "Jackson", "Martin",
        "Lee", "Patel", "Shah", "Nguyen", "Kim", "Chen", "Wang", "Singh", "Kumar", "Iyer", "Okafor", "Mensah",
        "Cohen", "Murphy", "Rossi", "Muller", "Novak", "Sato", "Tanaka", "Reyes", "Cruz", "Flores", "Rivera"]


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------

def npi_with_check_digit(base9: str) -> str:
    """Valid NPI: Luhn check digit computed over the '80840' prefix + 9 digits (CMS NPPES rule)."""
    digits = [int(d) for d in "80840" + base9]
    total = 0
    for i, d in enumerate(reversed(digits)):  # rightmost payload digit is doubled
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return base9 + str((10 - total % 10) % 10)


def sigmoid(z):
    return 1.0 / (1.0 + np.exp(-z))


def calibrate_intercept(z_no_intercept: np.ndarray, target: float) -> float:
    """Bisection: find b such that mean(sigmoid(b + z)) == target."""
    lo, hi = -15.0, 5.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if sigmoid(mid + z_no_intercept).mean() > target:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def to_weekday(d: date) -> date:
    wd = d.weekday()
    return d - timedelta(days=1) if wd == 5 else d + timedelta(days=1) if wd == 6 else d


def weighted_choice(rng, weights: dict):
    keys = list(weights)
    p = np.array([weights[k] for k in keys], dtype=float)
    return keys[rng.choice(len(keys), p=p / p.sum())]


# --------------------------------------------------------------------------------------
# Generators
# --------------------------------------------------------------------------------------

def gen_coders(rng, n=40):
    rows = []
    creds = rng.choice(["CPC", "CCS", "CPC-A"], size=n, p=[.55, .25, .20])
    for i in range(n):
        cred = creds[i]
        a, b = {"CPC": (3, 90), "CCS": (2, 90), "CPC-A": (4, 60)}[cred]
        rows.append({
            "coder_id": f"CDR{i + 1:03d}",
            "name": f"{rng.choice(FIRST)} {rng.choice(LAST)}",
            "credential": cred,
            "years_experience": int(rng.integers(0, 3) if cred == "CPC-A" else rng.integers(2, 25)),
            "error_rate": round(float(np.clip(rng.beta(a, b), 0.005, 0.15)), 4),
        })
    return pd.DataFrame(rows)


def gen_providers(rng, coders: pd.DataFrame):
    rows, used = [], set()
    pid = 0
    for spec, (count, taxonomy, _, _) in SPECIALTIES.items():
        for _ in range(count):
            pid += 1
            while True:
                base9 = "1" + "".join(map(str, rng.integers(0, 10, 8)))
                if base9 not in used:
                    used.add(base9)
                    break
            rows.append({
                "provider_id": f"PRV{pid:04d}",
                "npi": npi_with_check_digit(base9),
                "name": f"Dr. {rng.choice(FIRST)} {rng.choice(LAST)}",
                "specialty": spec,
                "taxonomy_code": taxonomy,
                "primary_coder_id": rng.choice(coders["coder_id"]),
                # latent documentation quality (not exported) - shifts denial logit
                "_doc_effect": rng.normal(0, 0.30),
                "_volume": rng.lognormal(0, 0.6),
            })
    return pd.DataFrame(rows)


def gen_patients_and_eligibility(rng, n_patients, as_of: date, history_days: int):
    shares = np.array([PAYER[p]["share"] for p in PAYER_IDS])
    shares = shares / shares.sum()
    window_start = as_of - timedelta(days=history_days)
    patients, elig = [], []
    for i in range(n_patients):
        pt_id = f"PT{i + 1:06d}"
        payer = rng.choice(PAYER_IDS, p=shares)
        medicare_like = payer in ("MEDICARE", "HARBORVIEW")
        age = int(rng.integers(65, 92) if medicare_like else rng.integers(18, 65))
        dob = as_of - timedelta(days=age * 365 + int(rng.integers(0, 365)))
        patients.append({
            "patient_id": pt_id,
            "mrn": f"MRN{rng.integers(10**7, 10**8)}",
            "first_name": rng.choice(FIRST),
            "last_name": rng.choice(LAST),
            "dob": dob.isoformat(),
            "gender": rng.choice(["F", "M"], p=[.53, .47]),
            "zip3": f"{rng.integers(100, 999)}",
        })

        def coverage(payer_id, eff, term):
            plan = rng.choice(PAYER[payer_id]["plan_types"])
            copay = {"HMO": [20, 25, 30], "PPO": [30, 40, 50], "EPO": [25, 35], "POS": [25, 35],
                     "HDHP": [0], "MEDICARE_PART_B": [0], "MEDICARE_ADVANTAGE_HMO": [0, 10, 15],
                     "MEDICARE_ADVANTAGE_PPO": [15, 20, 25], "MEDICAID_MCO": [0, 1, 3],
                     "MARKETPLACE": [25, 40, 60]}[plan]
            ded_max = {"HDHP": 3200, "MEDICARE_PART_B": 257, "MEDICAID_MCO": 0}.get(plan, 1500)
            return {
                "patient_id": pt_id, "payer_id": payer_id,
                "member_id": f"{payer_id[:3]}{rng.integers(10**8, 10**9)}",
                "plan_type": plan,
                "effective_date": eff.isoformat(),
                "term_date": term.isoformat() if term else None,
                "copay": float(rng.choice(copay)),
                "deductible_remaining": round(float(rng.uniform(0, ded_max)), 2) if ded_max else 0.0,
            }

        eff = window_start - timedelta(days=int(rng.integers(30, 2500)))
        if rng.random() < 0.09:  # payer switch mid-window -> eligibility-gap opportunities
            t = window_start + timedelta(days=int(rng.integers(60, history_days - 30)))
            new_payer = rng.choice([p for p in PAYER_IDS if p != payer and (p in ("MEDICARE", "HARBORVIEW")) == medicare_like]
                                   or [p for p in PAYER_IDS if p != payer])
            elig.append(coverage(payer, eff, t))
            elig.append(coverage(new_payer, t + timedelta(days=1), None))
        else:
            elig.append(coverage(payer, eff, None))
    return pd.DataFrame(patients), pd.DataFrame(elig)


def gen_payer_rules(rng):
    rows = []
    surgical_mri = {"73721", "27447", "29881"}
    for p in PAYER_IDS:
        strict = {"SUMMIT": 1.0, "MERIDIAN": .8, "LAKESHORE": .8, "HARBORVIEW": .7, "NORTHBRIDGE": .5, "KEYSTONE": .5,
                  "CRESTLINE": .5, "BLUERIVER": .4, "PACIFICA": .3, "MEDICARE": .2}[p]
        for cpt in CPT:
            if p == "MEDICARE":
                req = False  # traditional Medicare: no PA for these services
            elif cpt in surgical_mri:
                req = True
            elif cpt == "99215" and p in ("MERIDIAN", "LAKESHORE"):
                req = False
            else:
                req = False
            high_dollar = CPT[cpt][1] > 1000
            auto = int(round(35 - 15 * strict - (8 if high_dollar else 0)))
            block = int(round(80 - 15 * strict - (5 if high_dollar else 0)))
            rows.append({"payer_id": p, "cpt_code": cpt, "auto_submit_threshold": auto,
                         "block_threshold": block, "requires_prior_auth": req})
    return pd.DataFrame(rows)


def gen_claims(rng, n_claims, as_of, history_days, go_live, patients, elig, providers, coders, rules):
    window_start = as_of - timedelta(days=history_days)
    coder_err = dict(zip(coders["coder_id"], coders["error_rate"]))
    pa_req = {(r.payer_id, r.cpt_code): bool(r.requires_prior_auth) for r in rules.itertuples()}

    # patient -> coverage episodes (sorted)
    cov = {}
    for r in elig.itertuples():
        cov.setdefault(r.patient_id, []).append(
            (r.payer_id, date.fromisoformat(r.effective_date),
             date.fromisoformat(r.term_date) if isinstance(r.term_date, str) else None))

    prov_w = providers["_volume"].to_numpy()
    prov_idx = rng.choice(len(providers), size=n_claims, p=prov_w / prov_w.sum())
    pt_ids = patients["patient_id"].to_numpy()
    # mild volume growth over time (+15% over the window)
    u = rng.random(n_claims)
    day_offsets = (history_days * (np.sqrt(1 + u * (1.15**2 - 1)) - 1) / (1.15 - 1)).astype(int)

    rows = []
    for i in range(n_claims):
        prov = providers.iloc[prov_idx[i]]
        spec = prov["specialty"]
        _, _, cpt_mix, icd_mix = SPECIALTIES[spec]
        service = to_weekday(window_start + timedelta(days=int(day_offsets[i])))
        if service > as_of:
            service = as_of - timedelta(days=1)
        coder_id = prov["primary_coder_id"] if rng.random() < .85 else rng.choice(coders["coder_id"])
        cerr = coder_err[coder_id]
        cfac = cerr / 0.035

        cpt = weighted_choice(rng, cpt_mix)

        # --- delay to submission & pending status
        filing_late = False
        delay = int(np.clip(rng.lognormal(1.5, 0.7), 1, 45))
        days_back = (as_of - service).days
        recent_unbilled = days_back <= 14 and rng.random() < 0.85
        is_pending_era = recent_unbilled
        # prevalence multiplier: post go-live claims were scrubbed by Shield before submission
        post = service >= go_live and not is_pending_era
        mult = 0.15 if post else 1.0

        pt = pt_ids[rng.integers(len(pt_ids))]
        episodes = cov[pt]
        # payer: coverage in force on service date, unless front desk billed the stale payer
        eligibility_gap = False
        active = [e for e in episodes if e[1] <= service and (e[2] is None or service <= e[2])]
        payer = active[0][0] if active else episodes[-1][0]
        if len(episodes) > 1 and service > episodes[0][2] and rng.random() < 0.35 * mult:
            payer, eligibility_gap = episodes[0][0], True

        flimit = PAYER[payer]["filing_limit_days"]
        if rng.random() < 0.013 * mult:
            delay = flimit + int(rng.integers(1, 120))
            filing_late = True

        # --- diagnosis
        valid = VALID_PAIRS[cpt]
        dx_mismatch = rng.random() < min(0.35, cerr * 2.0 * mult)
        if dx_mismatch:
            pool = {k: v for k, v in icd_mix.items() if k not in valid} or \
                   {k: 1.0 for k in BILLABLE_ICD if k not in valid}
            icd = weighted_choice(rng, pool)
        else:
            pool = {k: v for k, v in icd_mix.items() if k in valid} or {k: 1.0 for k in valid}
            icd = weighted_choice(rng, pool)
        invalid_dx = False
        if icd in LEGACY_ICD and rng.random() < min(0.5, 3.0 * cerr) * mult:
            icd, invalid_dx = LEGACY_ICD[icd], True

        # --- laterality modifier
        modifier, modifier_error = None, False
        if CPT[cpt][3]:
            correct = "RT" if icd == "M17.11" else "LT" if icd == "M17.12" else rng.choice(["RT", "LT"])
            if rng.random() < min(0.4, 0.07 * cfac) * mult:
                modifier_error = True
                modifier = None if rng.random() < 0.5 else ("LT" if correct == "RT" else "RT")
            else:
                modifier = correct

        # --- prior auth
        requires_pa = pa_req[(payer, cpt)]
        pa_missing = False
        p_miss = (0.26 if payer == "SUMMIT" else 0.18) * mult
        if requires_pa and rng.random() < p_miss:
            pa_missing = True
            pa_number = None
        elif requires_pa or rng.random() < 0.03:
            pa_number = f"PA{rng.integers(10**9, 10**10)}"
        else:
            pa_number = None

        low_value = cpt == "29881" and icd in ("M17.11", "M17.12")
        amount = round(CPT[cpt][1] * float(rng.lognormal(0, 0.12)), 2)
        pos = rng.choice(CPT[cpt][2])

        submit = service + timedelta(days=delay)
        if recent_unbilled or submit > as_of:
            status, submit_date = "PENDING", None
        else:
            status, submit_date = "ADJUDICATE", submit

        z_wo_b = (W["pa_missing"] * pa_missing + W["dx_mismatch"] * dx_mismatch + W["invalid_dx"] * invalid_dx
                  + W["modifier_error"] * modifier_error + W["filing_late"] * filing_late
                  + W["eligibility_gap"] * eligibility_gap + W["low_value_procedure"] * low_value
                  + W["em_level5"] * (cpt == "99215") + W["high_dollar"] * (amount > 5000)
                  + W["coder_err"] * (cerr - 0.035) + prov["_doc_effect"])

        rows.append({
            "claim_id": f"CLM{i + 1:08d}", "patient_id": pt, "payer_id": payer,
            "provider_id": prov["provider_id"], "coder_id": coder_id,
            "cpt_code": cpt, "modifier": modifier, "icd10_code": icd, "units": 1,
            "place_of_service": pos, "amount": amount,
            "service_date": service, "submit_date": submit_date,
            "prior_auth_number": pa_number, "status": status,
            # hidden ground truth (dropped before export)
            "h_z": z_wo_b, "h_post": post,
            "h_pa_missing": pa_missing, "h_dx_mismatch": dx_mismatch, "h_invalid_dx": invalid_dx,
            "h_modifier_error": modifier_error, "h_filing_late": filing_late,
            "h_eligibility_gap": eligibility_gap, "h_low_value": low_value,
        })
    claims = pd.DataFrame(rows).sort_values(["service_date", "claim_id"]).reset_index(drop=True)
    return claims


def adjudicate(rng, claims, as_of, go_live):
    """Calibrate payer intercepts on pre-go-live claims, then sample outcomes for every submitted claim."""
    claims["h_p"] = np.nan
    intercepts = {}
    submitted = claims["status"] == "ADJUDICATE"
    for p in PAYER_IDS:
        m_pre = submitted & (claims["payer_id"] == p) & (~claims["h_post"])
        b = calibrate_intercept(claims.loc[m_pre, "h_z"].to_numpy(), PAYER[p]["target_denial_rate"])
        intercepts[p] = b
        m_all = (claims["payer_id"] == p)
        claims.loc[m_all, "h_p"] = sigmoid(b + claims.loc[m_all, "h_z"])

    lag = rng.integers(7, 31, size=len(claims))
    adj_dates, statuses, paid = [], [], []
    denied_flag = rng.random(len(claims)) < claims["h_p"].to_numpy()
    for i, r in enumerate(claims.itertuples()):
        if r.status == "PENDING":
            adj_dates.append(None); statuses.append("PENDING"); paid.append(None)
            continue
        adj = r.submit_date + timedelta(days=int(lag[i]))
        if adj > as_of:
            adj_dates.append(None); statuses.append("SUBMITTED"); paid.append(None)
        elif denied_flag[i]:
            adj_dates.append(adj); statuses.append("DENIED"); paid.append(0.0)
        else:
            adj_dates.append(adj); statuses.append("PAID")
            paid.append(round(r.amount * PAYER[r.payer_id]["allowed_ratio"] * float(rng.uniform(.9, 1.05)), 2))
    claims["adjudication_date"] = adj_dates
    claims["status"] = statuses
    claims["paid_amount"] = paid
    return claims, intercepts


def pick_denial_reason(rng, r):
    medicare = r.payer_id == "MEDICARE"
    nec_rarc = "N115" if medicare else "N130"
    options = []  # (weight, carc, rarc)
    if r.h_pa_missing:      options.append((W["pa_missing"], "CO-197", "M62"))
    if r.h_filing_late:     options.append((W["filing_late"], "CO-29", None))
    if r.h_eligibility_gap: options.append((W["eligibility_gap"], "CO-27", "N30"))
    if r.h_invalid_dx:      options.append((W["invalid_dx"], "CO-16", "M76"))
    if r.h_modifier_error:  options.append((W["modifier_error"], "CO-4", "M20"))
    if r.h_dx_mismatch:
        options.append((W["dx_mismatch"] * .65, "CO-50", nec_rarc))
        options.append((W["dx_mismatch"] * .35, "CO-11", "M76"))
    if r.h_low_value:       options.append((W["low_value_procedure"], "CO-50", nec_rarc))
    # unexplained / documentation-driven denials
    options += [(BASELINE_REASON_WEIGHT * .55, "CO-16", rng.choice(["MA130", "N290", "M51"])),
                (BASELINE_REASON_WEIGHT * .35, "CO-50", nec_rarc),
                (BASELINE_REASON_WEIGHT * .10, "CO-4", "M20")]
    w = np.array([o[0] for o in options])
    _, carc, rarc = options[rng.choice(len(options), p=w / w.sum())]
    return carc, rarc


def gen_denial_history(rng, claims, as_of):
    rows = []
    for r in claims[claims["status"] == "DENIED"].itertuples():
        carc, rarc = pick_denial_reason(rng, r)
        denial_date = r.adjudication_date
        window = PAYER[r.payer_id]["appeal_window_days"]
        allowed = round(r.amount * PAYER[r.payer_id]["allowed_ratio"], 2)
        p_appeal = min(.95, APPEAL_PROPENSITY[carc] + (.15 if r.amount > 1000 else 0))
        appeal_submitted = resolved = None
        recovery = 0.0
        if rng.random() < p_appeal:
            sub = denial_date + timedelta(days=int(rng.integers(5, 45)))
            if sub > as_of:
                status = "NOT_STARTED"
            else:
                appeal_submitted = sub
                res = sub + timedelta(days=int(rng.integers(30, 76)))
                if res > as_of:
                    status = "IN_PROGRESS"
                else:
                    resolved = res
                    status = "WON" if rng.random() < WIN_RATE[carc] else "LOST"
                    if status == "WON":
                        recovery = round(allowed * float(rng.uniform(.85, 1.0)), 2)
        else:
            status = "WRITTEN_OFF" if (as_of - denial_date).days > 60 else "NOT_STARTED"
        rows.append({
            "claim_id": r.claim_id, "carc_code": carc, "rarc_code": rarc,
            "denial_date": denial_date, "denied_amount": r.amount,
            "appeal_deadline": denial_date + timedelta(days=window),
            "appeal_status": status, "appeal_submitted_date": appeal_submitted,
            "appeal_resolved_date": resolved, "recovery_amount": recovery,
        })
    return pd.DataFrame(rows)


def reference_tables():
    code_ref = [{"code": c, "code_system": "CPT", "description": d, "effective_date": "2000-01-01",
                 "termination_date": None, "is_billable": True, "laterality_modifier_required": lat,
                 "base_charge": float(chg)} for c, (d, chg, _, lat) in CPT.items()]
    code_ref += [{"code": c, "code_system": "ICD-10-CM", "description": d, "effective_date": eff,
                  "termination_date": term, "is_billable": bill, "laterality_modifier_required": False,
                  "base_charge": None} for c, (d, eff, term, bill) in ICD.items()]
    xw = []
    for cpt in CPT:
        for icd in ICD:
            ok = icd in VALID_PAIRS[cpt]
            note = CROSSWALK_NOTES.get((cpt, icd))
            if not ICD[icd][3]:
                note = "Invalid/deleted ICD-10-CM code - claim will reject (CO-16 / M76)"
            elif note is None:
                note = "Supported pair" if ok else "Diagnosis does not support procedure (CO-11 / CO-50 risk)"
            xw.append({"cpt_code": cpt, "icd10_code": icd, "is_valid": ok and ICD[icd][3], "policy_note": note})
    return pd.DataFrame(code_ref), pd.DataFrame(xw)


# --------------------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "data"))
    ap.add_argument("--claims", type=int, default=50_000)
    ap.add_argument("--patients", type=int, default=5_000)
    ap.add_argument("--history-days", type=int, default=730)
    ap.add_argument("--as-of", default="2026-11-29", help="'today' for the dataset (YYYY-MM-DD)")
    ap.add_argument("--go-live-days-ago", type=int, default=182, help="Claims Shield go-live, days before as-of")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    rng = np.random.default_rng(args.seed)
    as_of = date.fromisoformat(args.as_of)
    go_live = as_of - timedelta(days=args.go_live_days_ago)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    coders = gen_coders(rng)
    providers = gen_providers(rng, coders)
    patients, elig = gen_patients_and_eligibility(rng, args.patients, as_of, args.history_days)
    rules = gen_payer_rules(rng)
    claims = gen_claims(rng, args.claims, as_of, args.history_days, go_live,
                        patients, elig, providers, coders, rules)
    claims, intercepts = adjudicate(rng, claims, as_of, go_live)
    denials = gen_denial_history(rng, claims, as_of)
    code_ref, crosswalk = reference_tables()

    # --- derived aggregates written back to dimension tables
    adj = claims[claims["status"].isin(["PAID", "DENIED"])].copy()
    adj["denied"] = adj["status"] == "DENIED"
    last12 = adj[adj["service_date"] >= as_of - timedelta(days=365)]
    prov_rate = last12.groupby("provider_id")["denied"].mean().round(4)
    providers["denial_rate_12m"] = providers["provider_id"].map(prov_rate).fillna(0.0)
    payer_rate = adj.groupby("payer_id")["denied"].mean().round(4)

    payers = pd.DataFrame([{
        "payer_id": p, "name": PAYER[p]["name"], "payer_type": PAYER[p]["payer_type"],
        "filing_limit_days": PAYER[p]["filing_limit_days"],
        "appeal_window_days": PAYER[p]["appeal_window_days"],
        "avg_denial_rate": float(payer_rate.get(p, 0.0)),
    } for p in PAYER_IDS])

    # --- export
    claims["risk_score"] = None  # filled by denial_risk_scorer UDF (Brick 5)
    claim_cols = ["claim_id", "patient_id", "payer_id", "provider_id", "coder_id", "cpt_code", "modifier",
                  "icd10_code", "units", "place_of_service", "amount", "service_date", "submit_date",
                  "adjudication_date", "prior_auth_number", "status", "paid_amount", "risk_score"]
    files = {
        "payers.csv": payers,
        "payer_rules.csv": rules,
        "providers.csv": providers[["provider_id", "npi", "name", "specialty", "taxonomy_code",
                                    "primary_coder_id", "denial_rate_12m"]],
        "coders.csv": coders,
        "patients.csv": patients,
        "eligibility.csv": elig,
        "claims.csv": claims[claim_cols],
        "denial_history.csv": denials,
        "code_reference.csv": code_ref,
        "cpt_icd_crosswalk.csv": crosswalk,
    }
    for name, df in files.items():
        df.to_csv(out / name, index=False, date_format="%Y-%m-%d")

    # --- summary
    print(f"Wrote {len(files)} files to {out.resolve()}")
    for name, df in files.items():
        print(f"  {name:<24} {len(df):>7,} rows")
    pre = adj[adj["service_date"] < go_live]
    post = adj[adj["service_date"] >= go_live]
    print(f"\nGo-live: {go_live}  |  status mix: {claims['status'].value_counts().to_dict()}")
    print(f"Denial rate  overall {adj['denied'].mean():.2%}   pre go-live {pre['denied'].mean():.2%}"
          f"   post go-live {post['denied'].mean():.2%}")
    print("\nPayer          target   pre      post     intercept")
    for p in PAYER_IDS:
        print(f"  {p:<12} {PAYER[p]['target_denial_rate']:.1%}   "
              f"{pre.loc[pre.payer_id == p, 'denied'].mean():.1%}    "
              f"{post.loc[post.payer_id == p, 'denied'].mean():.1%}    {intercepts[p]:+.2f}")
    print("\nTop CARC codes:")
    print(denials["carc_code"].value_counts(normalize=True).round(3).to_string())
    print("\nAppeal status:")
    print(denials["appeal_status"].value_counts().to_string())


if __name__ == "__main__":
    main()

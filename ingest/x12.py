"""
FirstPass — X12 5010 parsers for 837P (professional claims) and 835 (remittance advice / ERA).

Pure Python, no third-party library. Delimiters come from the ISA header (element separator = ISA[3],
component separator = ISA16, segment terminator = the character after ISA16), so files with any delimiter set and
with or without line breaks parse the same. Every problem is reported with its segment number.

Minimum necessary: patient names, dates of birth and addresses are read past, never returned.

    from x12 import parse
    result = parse(text)        # -> X12Result(kind='837P'|'835', claims=[...] or payments=[...], errors, warnings)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date


class X12Error(ValueError):
    pass


@dataclass
class X12Result:
    kind: str
    version: str = ""
    interchange_control: str = ""
    sender: str = ""
    claims: list = field(default_factory=list)       # 837P
    payments: list = field(default_factory=list)     # 835 claim payments
    payment_info: dict = field(default_factory=dict) # 835 BPR/TRN/payer
    errors: list = field(default_factory=list)       # (segment_no, message)
    warnings: list = field(default_factory=list)
    segments: int = 0


def segments(text: str):
    """Split an interchange into [(segment_no, [elements])], using the delimiters declared in ISA."""
    t = text.lstrip("﻿ \r\n\t")
    if not t.startswith("ISA") or len(t) < 106:
        raise X12Error("Not an X12 interchange: the file must start with an ISA segment")
    elem, comp, term = t[3], t[104], t[105]
    if elem.isalnum() or term.isalnum():
        raise X12Error("Malformed ISA header: cannot determine the delimiters")
    raw = [s.strip("\r\n\t ") for s in t.split(term)]
    out = []
    for i, s in enumerate(x for x in raw if x):
        out.append((i + 1, s.split(elem)))
    return out, comp


def _el(seg, i, default=""):
    return seg[i] if len(seg) > i else default


def _date(v):
    v = (v or "").strip()
    if re.fullmatch(r"\d{8}", v):
        try:
            return date(int(v[:4]), int(v[4:6]), int(v[6:8]))
        except ValueError:
            return None
    return None


def _amount(v):
    try:
        return round(float(v), 2) if v not in (None, "") else None
    except ValueError:
        return None


def _icd(code):
    """ICD-10-CM codes travel without the dot in X12 (M1712) -> M17.12."""
    c = code.strip().upper()
    return c if "." in c or len(c) <= 3 else c[:3] + "." + c[3:]


def _envelope(segs):
    isa = segs[0][1]
    st = next((s for _, s in segs if s[0] == "ST"), None)
    gs = next((s for _, s in segs if s[0] == "GS"), None)
    if not st:
        raise X12Error("No ST transaction set in the file")
    return isa, gs, st


def parse(text: str) -> X12Result:
    segs, comp = segments(text)
    isa, gs, st = _envelope(segs)
    kind_code = _el(st, 1)
    version = _el(gs, 8) if gs else _el(st, 3)
    if kind_code == "837":
        if "X223" in version:
            raise X12Error("837I (institutional) is not supported yet - export 837P (professional) claims")
        res = _parse_837p(segs, comp)
    elif kind_code == "835":
        res = _parse_835(segs, comp)
    else:
        raise X12Error(f"Unsupported transaction set ST01={kind_code} (supported: 837P, 835)")
    res.version, res.interchange_control, res.sender = version, _el(isa, 13).strip(), _el(isa, 6).strip()
    res.segments = len(segs)
    # envelope integrity: SE01 must equal the number of segments in each transaction
    count, n_st = 0, 0
    for no, s in segs:
        if s[0] == "ST":
            count, n_st = 1, n_st + 1
        elif s[0] == "SE":
            count += 1
            if _el(s, 1).isdigit() and int(_el(s, 1)) != count:
                res.warnings.append((no, f"SE01 says {_el(s, 1)} segments, counted {count}"))
        elif count:
            count += 1
    if not any(s[0] == "IEA" for _, s in segs):
        res.warnings.append((len(segs), "Missing IEA trailer: the file may be truncated"))
    return res


# ------------------------------------------------------------------------------------------------ 837P
def _parse_837p(segs, comp) -> X12Result:
    res = X12Result(kind="837P")
    hl_level = None
    ctx = {}               # subscriber / payer context (loop 2000B / 2010BA / 2010BB)
    billing_npi = None
    claim = None
    line = None

    def close_claim():
        if claim is not None:
            if not claim["lines"]:
                res.errors.append((claim["seg"], f"Claim {claim['ref']}: no service lines (SV1)"))
            res.claims.append(claim)

    for no, s in segs:
        sid = s[0]
        if sid == "HL":
            hl_level = _el(s, 3)
            if hl_level in ("20", "22"):
                close_claim()
                claim, line = None, None
            if hl_level == "22":
                ctx = {}
        elif sid == "NM1":
            q = _el(s, 1)
            if q == "85":
                billing_npi = _el(s, 9) if _el(s, 8) == "XX" else None
            elif q == "IL":
                ctx["member_id"] = _el(s, 9).strip()
            elif q == "PR":
                ctx["payer_name"], ctx["payer_id"] = _el(s, 3).strip(), _el(s, 9).strip()
            elif q == "82" and claim is not None:
                if line is not None:
                    line["rendering_npi"] = _el(s, 9)
                else:
                    claim["rendering_npi"] = _el(s, 9)
        elif sid == "CLM":
            close_claim()
            pos = _el(s, 5).split(comp)[0] if _el(s, 5) else ""
            claim = {"seg": no, "ref": _el(s, 1).strip(), "total_charge": _amount(_el(s, 2)), "pos": pos,
                     "member_id": ctx.get("member_id"), "payer_id": ctx.get("payer_id"),
                     "payer_name": ctx.get("payer_name"), "billing_npi": billing_npi, "rendering_npi": None,
                     "service_date": None, "prior_auth": None, "diagnoses": [], "lines": []}
            line = None
            if not claim["ref"]:
                res.errors.append((no, "CLM01 (patient control number) is empty"))
        elif claim is None:
            continue
        elif sid == "HI":
            for el in s[1:]:
                parts = el.split(comp)
                if len(parts) >= 2 and parts[0] in ("ABK", "ABF", "BK", "BF"):
                    claim["diagnoses"].append(_icd(parts[1]))
        elif sid == "REF" and _el(s, 1) == "G1":
            claim["prior_auth"] = _el(s, 2).strip()
        elif sid == "REF" and _el(s, 1) == "6R" and line is not None:
            line["line_ctrl"] = _el(s, 2).strip()
        elif sid == "DTP" and _el(s, 1) == "472":
            fmt, val = _el(s, 2), _el(s, 3)
            d = _date(val.split("-")[0]) if fmt == "RD8" else _date(val)
            if d is None:
                res.errors.append((no, f"Unreadable service date '{val}'"))
            if line is not None:
                line["service_date"] = d
            else:
                claim["service_date"] = d
        elif sid == "LX":
            line = {"seg": no, "line_no": int(_el(s, 1) or len(claim["lines"]) + 1), "cpt": None, "modifiers": [],
                    "charge": None, "units": None, "pos": None, "diag_ptrs": [], "service_date": None,
                    "rendering_npi": None, "line_ctrl": None}
            claim["lines"].append(line)
        elif sid == "SV1":
            if line is None:
                line = {"seg": no, "line_no": len(claim["lines"]) + 1, "modifiers": [], "diag_ptrs": [],
                        "service_date": None, "rendering_npi": None, "line_ctrl": None}
                claim["lines"].append(line)
            proc = _el(s, 1).split(comp)
            if proc[0] not in ("HC", ""):
                res.warnings.append((no, f"Procedure qualifier {proc[0]} is not HC (CPT/HCPCS)"))
            line["cpt"] = proc[1].strip().upper() if len(proc) > 1 else None
            line["modifiers"] = [m.strip().upper() for m in proc[2:6] if m.strip()]
            line["charge"] = _amount(_el(s, 2))
            line["units"] = _amount(_el(s, 4))
            line["pos"] = _el(s, 5) or None
            line["diag_ptrs"] = [int(p) for p in _el(s, 7).split(comp) if p.isdigit()]
        elif sid == "SE":
            close_claim()
            claim, line = None, None
    close_claim()
    return res


# ------------------------------------------------------------------------------------------------ 835
def _parse_835(segs, comp) -> X12Result:
    res = X12Result(kind="835")
    info = {"payer_name": None, "payer_id": None, "payment_amount": None, "payment_date": None, "check_number": None,
            "payment_method": None}
    clp = None
    svc = None
    loop = None

    def close():
        if clp is not None:
            res.payments.append(clp)

    for no, s in segs:
        sid = s[0]
        if sid == "BPR":
            info["payment_amount"], info["payment_method"] = _amount(_el(s, 2)), _el(s, 4)
            info["payment_date"] = _date(_el(s, 16))
        elif sid == "TRN":
            info["check_number"] = _el(s, 2).strip()
        elif sid == "N1":
            loop = _el(s, 1)
            if loop == "PR":
                info["payer_name"] = _el(s, 2).strip()
                if _el(s, 3) in ("XV", "PI"):
                    info["payer_id"] = _el(s, 4).strip()
        elif sid == "REF" and loop == "PR" and _el(s, 1) == "2U" and clp is None:
            info["payer_id"] = _el(s, 2).strip()
        elif sid == "DTM" and _el(s, 1) == "405" and info["payment_date"] is None:
            info["payment_date"] = _date(_el(s, 2))
        elif sid == "CLP":
            close()
            clp = {"seg": no, "ref": _el(s, 1).strip(), "status_code": _el(s, 2), "charge": _amount(_el(s, 3)),
                   "paid": _amount(_el(s, 4)), "patient_resp": _amount(_el(s, 5)), "payer_claim_ctrl": _el(s, 7),
                   "adjustments": [], "remarks": [], "lines": [], "service_date": None}
            svc = None
        elif clp is None:
            continue
        elif sid == "CAS":
            group = _el(s, 1)
            for k in range(2, len(s), 3):
                reason, amt = _el(s, k), _amount(_el(s, k + 1))
                if reason:
                    adj = {"group": group, "carc": reason, "amount": amt or 0.0}
                    (svc["adjustments"] if svc is not None else clp["adjustments"]).append(adj)
        elif sid == "MOA":
            clp["remarks"] += [x for x in s[3:8] if x]
        elif sid == "LQ" and _el(s, 1) == "HE":
            (svc["remarks"] if svc is not None else clp["remarks"]).append(_el(s, 2))
        elif sid == "DTM" and _el(s, 1) in ("232", "472"):
            d = _date(_el(s, 2))
            if svc is not None:
                svc["service_date"] = d
            elif clp["service_date"] is None:
                clp["service_date"] = d
        elif sid == "SVC":
            proc = _el(s, 1).split(comp)
            svc = {"seg": no, "cpt": proc[1].strip().upper() if len(proc) > 1 else None,
                   "modifiers": [m for m in proc[2:6] if m], "charge": _amount(_el(s, 2)), "paid": _amount(_el(s, 3)),
                   "units": _amount(_el(s, 5)) or 1, "adjustments": [], "remarks": [], "service_date": None,
                   "line_ctrl": None}
            clp["lines"].append(svc)
        elif sid == "REF" and _el(s, 1) == "6R" and svc is not None:
            svc["line_ctrl"] = _el(s, 2).strip()
        elif sid in ("SE", "PLB"):
            close()
            clp, svc = None, None
    close()
    res.payment_info = info
    if info["payment_date"] is None:
        res.warnings.append((1, "No payment date (BPR16 / DTM*405): adjudication date falls back to today"))
    return res

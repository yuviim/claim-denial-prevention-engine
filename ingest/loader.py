"""
FirstPass — validate + map imported files to FirstPass rows, and load them in one transaction.

837P / CSV claims -> STARTER_KIT.CLAIMS (one row per service line; FirstPass scores lines) + IMPORT_CLAIM_MAP
835 / CSV remits  -> CLAIMS status PAID|DENIED, paid amount, adjudication date; DENIAL_HISTORY (CARC/RARC,
                     appeal deadline from the payer's appeal window); REMIT_ADJUSTMENTS (every adjustment)
Matching like a billing system: patient by member ID (+ payer) via ELIGIBILITY, provider by NPI, payer by ID or
name; 835 claims by patient control number (CLP01 = CLM01) through IMPORT_CLAIM_MAP, lines by REF*6R or order.
Every record is validated first; only valid records load; duplicates (file hash, claim already imported) are skipped.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
from datetime import date, datetime, timedelta

CPT_RE = re.compile(r"^[0-9A-Z]{5}$")
ICD_RE = re.compile(r"^[A-TV-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$")
DENIAL_GROUPS = ("CO", "OA", "PI")
NOT_DENIAL_CARCS = {"45", "253", "1", "2", "3", "94", "59"}   # contractual / patient responsibility / informational

CLAIM_FIELDS = {   # target -> (required, synonyms for auto-mapping CSV headers)
    "claim_ref": (True, ["claim number", "claim id", "claim no", "patient control number", "pcn", "clm01", "account"]),
    "line_no": (False, ["line", "line number", "line no", "service line"]),
    "member_id": (True, ["member id", "subscriber id", "member", "insured id", "policy number"]),
    "payer": (True, ["payer id", "payer", "insurance", "payer name", "carrier"]),
    "npi": (True, ["rendering npi", "npi", "provider npi", "rendering provider npi"]),
    "cpt": (True, ["cpt", "procedure", "procedure code", "cpt code", "hcpcs"]),
    "modifier": (False, ["modifier", "mod", "modifier 1"]),
    "icd": (True, ["diagnosis", "icd", "icd10", "icd-10", "dx", "primary diagnosis", "diagnosis code"]),
    "units": (False, ["units", "qty", "quantity"]),
    "pos": (False, ["pos", "place of service"]),
    "charge": (True, ["charge", "billed", "amount", "billed amount", "charge amount"]),
    "service_date": (True, ["date of service", "dos", "service date", "from date"]),
    "prior_auth": (False, ["auth number", "prior auth", "authorization", "auth", "prior authorization"]),
}
REMIT_FIELDS = {
    "claim_ref": (True, ["claim number", "claim id", "patient control number", "pcn", "clp01", "account"]),
    "line_no": (False, ["line", "line number", "line no"]),
    "paid": (True, ["paid", "paid amount", "payment", "amount paid"]),
    "adjudication_date": (True, ["paid date", "remit date", "adjudication date", "check date", "payment date"]),
    "carc": (False, ["carc", "reason code", "adjustment reason", "denial code"]),
    "group": (False, ["group code", "adjustment group", "group"]),
    "rarc": (False, ["rarc", "remark code", "remark"]),
    "charge": (False, ["charge", "billed", "billed amount"]),
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def claim_id_for(source_ref: str, line_no: int) -> str:
    """Deterministic 12-char FirstPass id for an imported claim line ('IM' + 10 digits)."""
    h = int(hashlib.sha1(f"{source_ref}|{line_no}".encode()).hexdigest()[:15], 16)
    return f"IM{h % 10**10:010d}"


def parse_date(v):
    if v in (None, ""):
        return None
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%Y%m%d", "%m/%d/%Y", "%m/%d/%y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def parse_amount(v):
    if v in (None, ""):
        return None
    try:
        return round(float(str(v).replace("$", "").replace(",", "").strip()), 2)
    except ValueError:
        return None


class Reference:
    """Reference data from Exasol needed to match and validate records (loaded once per preview)."""

    def __init__(self, conn):
        q = lambda sql: conn.execute(sql).fetchall()   # noqa: E731
        self.payers = {r[0]: {"name": r[1], "appeal_days": int(r[2])} for r in
                       q("SELECT payer_id, name, appeal_window_days FROM STARTER_KIT.PAYERS")}
        self.payer_by_name = {v["name"].upper(): k for k, v in self.payers.items()}
        self.providers = {r[0]: r[1] for r in q("SELECT npi, provider_id FROM STARTER_KIT.PROVIDERS")}
        self.members = {}
        for pid, payer, member, eff, term in q("SELECT patient_id, payer_id, member_id, effective_date, term_date "
                                               "FROM STARTER_KIT.ELIGIBILITY"):
            self.members.setdefault(member.upper(), []).append((pid, payer, parse_date(eff), parse_date(term)))
        self.cpts = {r[0] for r in q("SELECT code FROM STARTER_KIT.CODE_REFERENCE WHERE code_system = 'CPT'")}
        self.icds = {r[0] for r in q("SELECT code FROM STARTER_KIT.CODE_REFERENCE WHERE code_system = 'ICD-10-CM'")}
        self.map = {}
        for ref, line, cid in q("SELECT source_ref, line_no, claim_id FROM STARTER_KIT.IMPORT_CLAIM_MAP"):
            self.map.setdefault(ref, {})[int(line)] = cid
        self.known_hashes = {r[0]: r[1] for r in q("SELECT file_sha256, batch_id FROM STARTER_KIT.IMPORT_BATCHES")}

    def payer(self, pid, name):
        if pid and pid.upper() in self.payers:
            return pid.upper()
        n = (name or pid or "").upper().strip()
        if n in self.payer_by_name:
            return self.payer_by_name[n]
        for full, key in self.payer_by_name.items():          # "UNITEDHEALTHCARE" vs "UnitedHealthcare"
            if n and (n in full or full in n):
                return key
        return None

    def patient(self, member, payer, dos):
        cands = self.members.get((member or "").upper(), [])
        for pid, p, eff, term in cands:
            if p == payer and (dos is None or ((eff is None or eff <= dos) and (term is None or dos <= term))):
                return pid, None
        if cands:
            return cands[0][0], "member found but coverage with this payer is not active on the date of service"
        return None, None


# ------------------------------------------------------------------------------------------------ claims
def map_claims(claims, ref: Reference, source: str):
    """claims: parsed 837P claims (or CSV rows shaped the same) -> (rows, errors, warnings, skipped)."""
    rows, errors, warnings, skipped = [], [], [], 0
    today = date.today()
    seen = set()
    for cl in claims:
        where = cl.get("where") or f"segment {cl.get('seg', '?')}"
        payer = ref.payer(cl.get("payer_id"), cl.get("payer_name"))
        if not payer:
            errors.append((where, f"Claim {cl['ref']}: unknown payer '{cl.get('payer_id') or cl.get('payer_name')}' "
                                  "(add it to Payers or use the FirstPass payer ID)"))
            continue
        for ln in cl["lines"]:
            lwhere = ln.get("where") or f"segment {ln.get('seg', '?')}"
            key = (cl["ref"], ln["line_no"])
            if key in seen:
                errors.append((lwhere, f"Claim {cl['ref']} line {ln['line_no']} appears twice in this file"))
                continue
            seen.add(key)
            if ln["line_no"] in ref.map.get(cl["ref"], {}):
                skipped += 1
                continue
            problems = []
            dos = ln.get("service_date") or cl.get("service_date")
            if dos is None:
                problems.append("missing date of service")
            elif dos > today:
                problems.append(f"date of service {dos} is in the future")
            patient, pwarn = ref.patient(cl.get("member_id"), payer, dos)
            if not patient:
                problems.append(f"member ID '{cl.get('member_id')}' not found (load eligibility / patient master first)")
            elif pwarn:
                warnings.append((lwhere, f"Claim {cl['ref']} line {ln['line_no']}: {pwarn}"))
            npi = ln.get("rendering_npi") or cl.get("rendering_npi") or cl.get("billing_npi")
            provider = ref.providers.get((npi or "").strip())
            if not provider:
                problems.append(f"rendering NPI '{npi}' is not a known provider")
            cpt = (ln.get("cpt") or "").upper()
            if not CPT_RE.match(cpt):
                problems.append(f"invalid CPT/HCPCS code '{cpt}'")
            elif cpt not in ref.cpts:
                warnings.append((lwhere, f"CPT {cpt} not in the code reference (scored with fewer features)"))
            dx = cl.get("diagnoses") or []
            ptr = (ln.get("diag_ptrs") or [1])[0]
            icd = (dx[ptr - 1] if 0 < ptr <= len(dx) else (dx[0] if dx else "")).upper()
            if not ICD_RE.match(icd):
                problems.append(f"invalid or missing ICD-10 diagnosis '{icd}'")
            elif icd not in ref.icds:
                warnings.append((lwhere, f"ICD-10 {icd} not in the code reference"))
            charge = ln.get("charge")
            if charge is None or charge <= 0:
                problems.append("charge must be > 0")
            units = int(round(ln.get("units") or 1))
            if not 1 <= units <= 9999:
                problems.append(f"units {units} out of range")
            pos = str(ln.get("pos") or cl.get("pos") or "11").zfill(2)[:2]
            mods = ln.get("modifiers") or []
            pa = (cl.get("prior_auth") or "") or None
            if pa and len(pa) > 15:
                warnings.append((lwhere, "prior auth number truncated to 15 characters"))
                pa = pa[:15]
            if problems:
                errors.append((lwhere, f"Claim {cl['ref']} line {ln['line_no']}: " + "; ".join(problems)))
                continue
            rows.append({"claim_id": claim_id_for(cl["ref"], ln["line_no"]), "source_ref": cl["ref"],
                         "line_no": ln["line_no"], "patient_id": patient, "payer_id": payer, "provider_id": provider,
                         "cpt_code": cpt, "modifier": (mods[0][:2] if mods else None), "icd10_code": icd,
                         "units": units, "place_of_service": pos, "amount": charge, "service_date": dos,
                         "prior_auth_number": pa})
    return rows, errors, warnings, skipped


# ------------------------------------------------------------------------------------------------ remits
def map_remits(payments, info, ref: Reference, conn):
    """payments: parsed 835 claim payments (or CSV rows shaped the same) -> (updates, errors, warnings, skipped)."""
    updates, errors, warnings, skipped = [], [], [], 0
    adj_date = info.get("payment_date") or date.today()
    existing = {}
    refs = sorted({p["ref"] for p in payments})
    if refs:   # direct claim ids (claims that were not imported, e.g. created natively)
        for i in range(0, len(refs), 500):
            part = refs[i:i + 500]
            for cid, payer, amount in conn.execute(
                    "SELECT claim_id, payer_id, amount FROM STARTER_KIT.CLAIMS WHERE claim_id IN ({ids})",
                    {"ids": part}).fetchall():
                existing[cid] = (payer, float(amount))
    for p in payments:
        where = p.get("where") or f"segment {p.get('seg', '?')}"
        if p.get("status_code") == "22":
            warnings.append((where, f"Claim {p['ref']}: reversal (CLP02=22) skipped"))
            skipped += 1
            continue
        lines_map = ref.map.get(p["ref"])
        if lines_map:
            targets = sorted(lines_map.items())
        elif p["ref"] in existing:
            targets = [(1, p["ref"])]
        else:
            errors.append((where, f"Remit for unknown claim {p['ref']} (import its 837 / claims first)"))
            continue
        svcs = p.get("lines") or []
        for idx, (line_no, cid) in enumerate(targets):
            svc = None
            if svcs:
                svc = next((s for s in svcs if (s.get("line_ctrl") or "").endswith(f"-{line_no}")), None)
                if svc is None and idx < len(svcs):
                    svc = svcs[idx]
            if svcs and svc is None:
                warnings.append((where, f"Claim {p['ref']} line {line_no}: no matching service line in the remit"))
                continue
            paid = (svc["paid"] if svc else p.get("paid")) or 0.0
            charge = (svc["charge"] if svc else p.get("charge")) or 0.0
            adjs = (svc["adjustments"] if svc and svc.get("adjustments") else p.get("adjustments")) or []
            remarks = (svc["remarks"] if svc and svc.get("remarks") else p.get("remarks")) or []
            denied = paid <= 0 and (p.get("status_code") == "4" or charge > 0)
            denial = None
            if denied:
                d = next((a for a in adjs if a["group"] in DENIAL_GROUPS and a["carc"] not in NOT_DENIAL_CARCS), None) \
                    or next((a for a in adjs if a["group"] in DENIAL_GROUPS), None)
                carc = f"{d['group']}-{d['carc']}" if d else "CO-16"
                if not d:
                    warnings.append((where, f"Claim {p['ref']} line {line_no}: denied without a CO/OA/PI reason; "
                                            "recorded as CO-16"))
                denial = {"carc": carc[:8], "rarc": (remarks[0][:8] if remarks else None),
                          "denied_amount": round(charge - paid, 2) if charge else 0.0}
            updates.append({"claim_id": cid, "source_ref": p["ref"], "line_no": line_no, "paid": round(paid, 2),
                            "status": "DENIED" if denied else "PAID", "adjudication_date": adj_date,
                            "denial": denial, "adjustments": adjs, "remark": remarks[0] if remarks else None})
    return updates, errors, warnings, skipped


# ------------------------------------------------------------------------------------------------ CSV
def csv_headers_and_rows(text):
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        return [], []
    return [h.strip() for h in rows[0]], rows[1:]


def suggest_mapping(headers, fields):
    norm = {h: re.sub(r"[^a-z0-9 ]", " ", h.lower()).strip() for h in headers}
    out = {}
    for target, (_, syns) in fields.items():
        for h, n in norm.items():
            if h in out.values():
                continue
            if n in syns or n.replace(" ", "_") == target or any(n == s for s in syns):
                out[target] = h
                break
        if target not in out:
            for h, n in norm.items():
                if h not in out.values() and any(s in n for s in syns if len(s) > 3):
                    out[target] = h
                    break
    return out


def guess_csv_target(headers):
    c = suggest_mapping(headers, CLAIM_FIELDS)
    r = suggest_mapping(headers, REMIT_FIELDS)
    claims_hits = sum(1 for k, (req, _) in CLAIM_FIELDS.items() if req and k in c)
    remit_hits = sum(1 for k, (req, _) in REMIT_FIELDS.items() if req and k in r)
    return "remits" if remit_hits >= 3 and "cpt" not in c else ("claims" if claims_hits >= 4 else "claims")


def csv_to_claims(headers, rows, mapping):
    idx = {t: headers.index(h) for t, h in mapping.items() if h in headers}
    get = lambda r, t: (r[idx[t]].strip() if t in idx and idx[t] < len(r) else "")   # noqa: E731
    claims = {}
    for n, r in enumerate(rows, start=2):
        ref = get(r, "claim_ref")
        cl = claims.setdefault(ref, {"ref": ref, "where": f"row {n}", "member_id": get(r, "member_id"),
                                     "payer_id": get(r, "payer"), "payer_name": get(r, "payer"),
                                     "rendering_npi": get(r, "npi"), "prior_auth": get(r, "prior_auth") or None,
                                     "diagnoses": [], "lines": [], "service_date": None, "pos": get(r, "pos")})
        icd = get(r, "icd").upper()
        if icd and "." not in icd and len(icd) > 3:
            icd = icd[:3] + "." + icd[3:]
        if icd not in cl["diagnoses"]:
            cl["diagnoses"].append(icd)
        line_no = int(get(r, "line_no")) if get(r, "line_no").isdigit() else len(cl["lines"]) + 1
        cl["lines"].append({"where": f"row {n}", "line_no": line_no, "cpt": get(r, "cpt"),
                            "modifiers": [get(r, "modifier")] if get(r, "modifier") else [],
                            "charge": parse_amount(get(r, "charge")), "units": parse_amount(get(r, "units")) or 1,
                            "pos": get(r, "pos") or None, "diag_ptrs": [cl["diagnoses"].index(icd) + 1],
                            "service_date": parse_date(get(r, "service_date")), "rendering_npi": get(r, "npi")})
        if get(r, "service_date") and parse_date(get(r, "service_date")) is None:
            cl["lines"][-1]["service_date"] = None
    return list(claims.values())


def csv_to_remits(headers, rows, mapping):
    idx = {t: headers.index(h) for t, h in mapping.items() if h in headers}
    get = lambda r, t: (r[idx[t]].strip() if t in idx and idx[t] < len(r) else "")   # noqa: E731
    out, first_date = {}, None
    for n, r in enumerate(rows, start=2):
        ref = get(r, "claim_ref")
        d = parse_date(get(r, "adjudication_date"))
        first_date = first_date or d
        p = out.setdefault(ref, {"ref": ref, "where": f"row {n}", "status_code": None, "lines": [], "adjustments": [],
                                 "remarks": [], "paid": 0.0, "charge": 0.0})
        carc = get(r, "carc").upper().replace(" ", "")
        group = (get(r, "group") or (carc.split("-")[0] if "-" in carc else "CO")).upper()
        carc = carc.split("-")[-1] if carc else ""
        line = {"line_ctrl": f"{ref}-{get(r, 'line_no')}" if get(r, "line_no") else None,
                "paid": parse_amount(get(r, "paid")) or 0.0, "charge": parse_amount(get(r, "charge")) or 0.0,
                "adjustments": [{"group": group, "carc": carc, "amount": 0.0}] if carc else [],
                "remarks": [get(r, "rarc")] if get(r, "rarc") else []}
        p["lines"].append(line)
    return list(out.values()), {"payment_date": first_date}


# ------------------------------------------------------------------------------------------------ load
def new_batch_id(kind):
    return f"{kind}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def _lit(conn, v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, date):
        return f"DATE {conn.format.quote(v.isoformat())}"
    return conn.format.quote(str(v))


def _insert(conn, table, cols, rows, batch=500):
    for i in range(0, len(rows), batch):
        values = ",\n".join("(" + ", ".join(_lit(conn, r[c]) for c in cols) + ")" for r in rows[i:i + batch])
        conn.execute(f"INSERT INTO STARTER_KIT.{table} ({', '.join(cols)}) VALUES {values}")


def load_claims(conn, batch_id, rows, mode):
    status = "SUBMITTED" if mode == "SUBMITTED" else "PENDING"
    for r in rows:
        r["status"], r["submit_date"], r["batch_id"] = status, (date.today() if status == "SUBMITTED" else None), batch_id
    _insert(conn, "CLAIMS", ["claim_id", "patient_id", "payer_id", "provider_id", "cpt_code", "modifier", "icd10_code",
                             "units", "place_of_service", "amount", "service_date", "submit_date",
                             "prior_auth_number", "status"], rows)
    _insert(conn, "IMPORT_CLAIM_MAP", ["source_ref", "line_no", "claim_id", "batch_id"], rows)
    return len(rows)


def load_remits(conn, batch_id, updates, ref: Reference):
    denials = 0
    for u in updates:
        conn.execute("""UPDATE STARTER_KIT.CLAIMS SET status = {s}, paid_amount = {p}, adjudication_date = {d},
                        submit_date = COALESCE(submit_date, {d}) WHERE claim_id = {c}""",
                     {"s": u["status"], "p": u["paid"], "d": u["adjudication_date"], "c": u["claim_id"]})
        if u["denial"]:
            denials += 1
            payer = conn.execute("SELECT payer_id FROM STARTER_KIT.CLAIMS WHERE claim_id = {c}",
                                 {"c": u["claim_id"]}).fetchval()
            window = ref.payers.get(payer, {}).get("appeal_days", 90)
            # MERGE (update-or-insert): a corrected remit replaces the denial; no DELETE privilege needed
            conn.execute("""MERGE INTO STARTER_KIT.DENIAL_HISTORY t
                            USING (SELECT {c} AS claim_id, {carc} AS carc_code, {rarc} AS rarc_code, {d} AS denial_date,
                                          {amt} AS denied_amount, {dl} AS appeal_deadline) s
                            ON t.claim_id = s.claim_id
                            WHEN MATCHED THEN UPDATE SET t.carc_code = s.carc_code, t.rarc_code = s.rarc_code,
                                 t.denial_date = s.denial_date, t.denied_amount = s.denied_amount,
                                 t.appeal_deadline = s.appeal_deadline
                            WHEN NOT MATCHED THEN INSERT (claim_id, carc_code, rarc_code, denial_date, denied_amount,
                                 appeal_deadline, appeal_status)
                                 VALUES (s.claim_id, s.carc_code, s.rarc_code, s.denial_date, s.denied_amount,
                                         s.appeal_deadline, 'NOT_STARTED')""",
                         {"c": u["claim_id"], "carc": u["denial"]["carc"], "rarc": u["denial"]["rarc"],
                          "d": u["adjudication_date"], "amt": u["denial"]["denied_amount"],
                          "dl": u["adjudication_date"] + timedelta(days=window)})
    adj_rows = [{"claim_id": u["claim_id"], "batch_id": batch_id, "group_code": a["group"][:2], "carc": a["carc"][:8],
                 "amount": round(a["amount"] or 0.0, 2), "rarc": (u["remark"] or None) and u["remark"][:8],
                 "remit_date": u["adjudication_date"]} for u in updates for a in u["adjustments"]]
    if adj_rows:
        _insert(conn, "REMIT_ADJUSTMENTS", ["claim_id", "batch_id", "group_code", "carc", "amount", "rarc",
                                            "remit_date"], adj_rows)
    return len(updates), denials

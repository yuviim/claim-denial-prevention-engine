"""
Appeal letter drafting for Screen 5.

Privacy design: the prompt contains claim / code / denial facts only. Patient identifiers are
never sent to the model and never stored in appeal_letters: the model writes the placeholders
[PATIENT NAME], [MEMBER ID], [DATE OF BIRTH], and fill_phi() substitutes them locally, at
display / download time. (Real PHI to any external API additionally requires a BAA.)

Key resolution (same convention as the persona-metrics skill): ANTHROPIC_API_KEY, else
~/.exasol-starter-kit/credentials/anthropic_api_key (create with dashserverskills/setup-llm-key.sh).
Read on every request, so adding a key needs no restart. No key -> deterministic template draft.
"""
import json
import os
import re
from pathlib import Path

MODEL = "claude-opus-5-5"
KEY_FILE = Path.home() / ".exasol-starter-kit" / "credentials" / "anthropic_api_key"
PLACEHOLDERS = {"[PATIENT NAME]": "PATIENT_NAME", "[MEMBER ID]": "MEMBER_ID", "[DATE OF BIRTH]": "DOB"}

SYSTEM = """You are a senior revenue-cycle appeals specialist at a US physician group. You write first-level \
appeal letters for denied professional claims (X12 837P). For Medicare fee-for-service the first level is a \
Request for Redetermination; for Medicare Advantage and Medicaid managed care it is a first-level provider \
appeal / reconsideration; for commercial payers it is a first-level provider appeal.

Rules:
1. Use only the facts provided. Never invent clinical findings, dates, test results, policy numbers, \
authorization numbers, or quotations from the medical record. Where the argument needs evidence that is not in \
the facts, insert a bracketed placeholder, e.g. [ATTACH: operative report for DOS] or [CITE: payer medical policy \
number and section].
2. Patient identifiers: write exactly [PATIENT NAME], [MEMBER ID] and [DATE OF BIRTH] wherever they belong. \
Never fill them in and never invent them.
3. Address the specific denial reason (CARC and RARC) directly in the first paragraph, then argue it:
   - CO-197 (authorization absent): if an authorization number is in the facts, cite it as obtained before the \
service; otherwise request retro-authorization review and leave [ATTACH: authorization approval].
   - CO-50 / CO-11 (medical necessity, diagnosis-procedure mismatch): tie the diagnosis to the service, reference \
documentation placeholders (history, conservative treatment, imaging) and request the payer's applicable policy.
   - CO-16 (missing information / billing error): state that a corrected claim (frequency code 7) accompanies \
the appeal and what was corrected, using only corrections listed in coding_findings, plus [ATTACH: corrected claim].
   - CO-4 (modifier): state the corrected modifier only if it appears in coding_findings or the facts.
   - CO-27 (coverage terminated): request eligibility review for the date of service and leave \
[ATTACH: eligibility verification (270/271) for DOS].
   - CO-29 (timely filing): argue only with proof-of-timely-filing placeholders, e.g. \
[ATTACH: clearinghouse acceptance report (999/277CA) dated ...].
4. Corrections in coding_findings are proposals from an automated checker: present them as corrections made on \
the enclosed corrected claim, never as clinical facts.
5. Professional, concise, factual. 250-450 words for the letter body. Plain text only, no markdown.
6. Structure: [DATE] line; [PAYER APPEALS ADDRESS]; an RE block (Patient, Member ID, Date of birth, Claim number, \
Date of service, CPT / modifier, ICD-10, Billed amount, Denial date, CARC / RARC); salutation; body; closing with \
the provider name and NPI followed by [PROVIDER SIGNATURE BLOCK].
7. After the letter, output a line that says exactly ENCLOSURES: followed by one enclosure per line, each \
starting with "- "."""

FACT_FIELDS = ["CLAIM_ID", "PAYER", "PAYER_TYPE", "APPEAL_WINDOW_DAYS", "DATE_OF_SERVICE", "SUBMIT_DATE",
               "FILING_LIMIT_DAYS", "CPT", "CPT_DESC", "MODIFIER", "ICD", "ICD_DESC", "POS", "UNITS",
               "BILLED_AMOUNT", "PRIOR_AUTH_NUMBER", "PROVIDER", "PROVIDER_NPI", "SPECIALTY", "CARC", "CARC_DESC",
               "CARC_CATEGORY", "RARC", "DENIAL_DATE", "DEADLINE"]


# USD per million tokens (input, output, cache read). Estimates for the log; check current pricing.
PRICES = {"claude-opus-5-5": (4.00, 20.00, 0.20), "claude-opus-5": (5.00, 25.00, 0.50),
          "claude-opus-4-8": (5.00, 25.00, 0.50)}


def estimate_cost(model, tokens_in, tokens_out, cache_read=0):
    pin, pout, pcache = PRICES.get(model or MODEL, PRICES[MODEL])
    return ((tokens_in or 0) * pin + (tokens_out or 0) * pout + (cache_read or 0) * pcache) / 1e6


class LetterError(Exception):
    pass


def api_key_source():
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "environment"
    if KEY_FILE.exists() and KEY_FILE.read_text().strip():
        return "key file"
    return None


def _api_key():
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key.strip()
    if KEY_FILE.exists():
        return KEY_FILE.read_text().strip() or None
    return None


def prompt_facts(ctx):
    """The exact, PHI-free facts sent to the model (also shown to the user)."""
    facts = {k.lower(): ctx.get(k) for k in FACT_FIELDS if ctx.get(k) not in (None, "")}
    try:
        coding = json.loads(ctx.get("CODING_CHECK") or "{}")
    except ValueError:
        coding = {}
    findings = [r.get("reason") for r in coding.get("reasons", []) if r.get("severity") in ("FAIL", "WARN")
                and r.get("rule") != "LEARNED_CODING_RISK"]
    if findings:
        facts["coding_findings"] = findings
    facts["payer_history_for_this_denial_reason"] = {
        "appeals_decided": int(ctx.get("HIST_DECIDED") or 0), "appeals_won": int(ctx.get("HIST_WON") or 0)}
    return facts


def _split(text):
    parts = re.split(r"\n\s*ENCLOSURES:\s*\n", text.strip(), maxsplit=1)
    letter = parts[0].strip()
    enclosures = []
    if len(parts) == 2:
        enclosures = [ln.strip()[2:].strip() for ln in parts[1].splitlines() if ln.strip().startswith("- ")]
    return letter, enclosures


def draft_with_claude(facts):
    import anthropic   # imported lazily so the app still loads if the package is missing

    key = _api_key()
    if not key:
        raise LetterError("No Anthropic API key configured.")
    client = anthropic.Anthropic(api_key=key, timeout=180.0, max_retries=2)
    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",                 # re-run on a fallback model if the request is declined
            output_config={"effort": "medium"},  # explicit: routine drafting; thinking stays adaptive
            system=SYSTEM,
            messages=[{"role": "user", "content": "Draft the appeal letter for this denied claim.\n\n"
                                                  "Claim facts (JSON):\n" + json.dumps(facts, indent=2, default=str)}],
        )
    except anthropic.AuthenticationError:
        raise LetterError("The Anthropic API key was rejected.")
    except anthropic.PermissionDeniedError:
        raise LetterError("The API key lacks permission for this model.")
    except anthropic.RateLimitError:
        raise LetterError("Rate limited by the Anthropic API; try again shortly.")
    except anthropic.APIStatusError as e:
        raise LetterError(f"Anthropic API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError:
        raise LetterError("Could not reach the Anthropic API (network).")
    if resp.stop_reason == "refusal":
        raise LetterError("The model declined to draft this letter.")
    if resp.stop_reason == "max_tokens":
        raise LetterError("The draft was cut off (max_tokens); try again.")
    text = "".join(b.text for b in resp.content if b.type == "text")
    letter, enclosures = _split(text)
    return {"source": "CLAUDE", "model": resp.model, "letter": letter, "enclosures": enclosures,
            "input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
            "request_id": getattr(resp, "_request_id", None) or ""}


ARGUMENTS = {
    "CO-197": ("authorization", "The service was medically necessary and scheduled with the payer's authorization "
               "requirements in mind. We request review of the enclosed authorization documentation, or "
               "retro-authorization review if the authorization was not linked to the claim. "
               "[ATTACH: authorization approval or retro-authorization request]"),
    "CO-50": ("medical necessity", "The enclosed documentation supports the medical necessity of this service for the "
              "diagnosis billed. We request review against the applicable medical policy. "
              "[ATTACH: clinical notes, history of conservative treatment, imaging] [CITE: payer medical policy]"),
    "CO-11": ("diagnosis/procedure consistency", "A corrected claim accompanies this appeal with the diagnosis that "
              "supports the procedure. [ATTACH: corrected claim (frequency code 7)] [ATTACH: clinical notes]"),
    "CO-16": ("missing information", "A corrected claim with the missing or invalid information completed "
              "accompanies this appeal. [ATTACH: corrected claim (frequency code 7)]"),
    "CO-4": ("modifier", "A corrected claim with the appropriate modifier accompanies this appeal. "
             "[ATTACH: corrected claim (frequency code 7)] [ATTACH: operative/procedure note]"),
    "CO-27": ("eligibility", "We request eligibility review: our records indicate coverage for the date of service. "
              "[ATTACH: eligibility verification (270/271) for DOS]"),
    "CO-29": ("timely filing", "The claim was submitted within the timely filing limit. "
              "[ATTACH: clearinghouse acceptance report (999/277CA) showing original submission date]"),
}


def draft_template(ctx):
    """Deterministic fallback used when no API key is configured. Clearly labelled as a template."""
    carc = ctx.get("CARC") or ""
    topic, argument = ARGUMENTS.get(carc, ("denial", "We request reconsideration. [ATTACH: supporting documentation]"))
    level = ("Request for Redetermination" if ctx.get("PAYER_TYPE") == "MEDICARE_FFS"
             else "First-level provider appeal")
    try:
        findings = [r["reason"] for r in json.loads(ctx.get("CODING_CHECK") or "{}").get("reasons", [])
                    if r.get("severity") == "FAIL"]
    except ValueError:
        findings = []
    correction = ("\n\nCorrections on the enclosed corrected claim: " + "; ".join(findings)) if findings else ""
    letter = f"""[DATE]

[PAYER APPEALS ADDRESS]
{ctx.get('PAYER')}

RE: {level}
Patient: [PATIENT NAME]
Member ID: [MEMBER ID]
Date of birth: [DATE OF BIRTH]
Claim number: {ctx.get('CLAIM_ID')}
Date of service: {ctx.get('DATE_OF_SERVICE')}
CPT / modifier: {ctx.get('CPT')}{' / ' + ctx['MODIFIER'] if ctx.get('MODIFIER') else ''} ({ctx.get('CPT_DESC')})
ICD-10: {ctx.get('ICD')} ({ctx.get('ICD_DESC')})
Billed amount: ${float(ctx.get('BILLED_AMOUNT') or 0):,.2f}
Denial date: {ctx.get('DENIAL_DATE')}
CARC / RARC: {carc}{' / ' + ctx['RARC'] if ctx.get('RARC') else ''}

Dear Appeals Department,

We are writing to appeal the denial of the claim above, denied under {carc} ({ctx.get('CARC_DESC')}). We believe \
the {topic} denial should be overturned.

{argument}{correction}

Please reprocess the claim for payment. Contact our billing office with any questions.

Sincerely,

{ctx.get('PROVIDER')} (NPI {ctx.get('PROVIDER_NPI')}), {ctx.get('SPECIALTY')}
[PROVIDER SIGNATURE BLOCK]"""
    enclosures = sorted(set(re.findall(r"\[ATTACH: ([^\]]+)\]", argument))) or ["Supporting documentation"]
    return {"source": "TEMPLATE", "model": None, "letter": letter, "enclosures": enclosures,
            "input_tokens": 0, "output_tokens": 0, "request_id": ""}


def fill_phi(text, phi):
    """Substitute PHI placeholders locally (never persisted, never sent to the model)."""
    out = text or ""
    for placeholder, key in PLACEHOLDERS.items():
        value = (phi or {}).get(key)
        if value:
            out = out.replace(placeholder, str(value))
    return out

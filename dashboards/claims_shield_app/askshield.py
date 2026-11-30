"""
Ask Shield engine: natural-language question -> Claude -> Exasol MCP server -> SQL -> results.

* The Exasol MCP server runs as a local HTTP service (dashboards/start_ask_mcp.sh) as the database
  user CLAIMS_SHIELD_ASK: read-only, no PATIENTS / ELIGIBILITY, PHI-safe views. Those limits are
  enforced by Exasol and the MCP server, not by this prompt. This app holds no DB credentials -
  only the MCP URL.
* Claude's API-side MCP connector needs a public URL, so this app is the MCP client: Claude calls
  a curated subset of the MCP tools, we forward each call to the local server, and Claude finishes
  by calling present_answer(sql, ...). We then re-run that final SQL through MCP for display.
"""
import asyncio
import json
import time

import letters   # shared API-key resolution (env, then ~/.exasol-starter-kit/credentials/anthropic_api_key)

MCP_URL = "http://127.0.0.1:4896/mcp"
MODEL = letters.MODEL
MAX_TURNS = 10
MAX_ROWS = 1000
MCP_TOOLS = ["find_exasol_tables_and_views", "describe_exasol_tables_and_views", "execute_exasol_query",
             "describe_exasol_built_in_function"]
CLAIM_LEVEL_COLUMNS = {"CLAIM_ID", "PATIENT_ID", "PRIOR_AUTH_NUMBER", "AUTH_NUMBER", "EHR_AUTH_NUMBER",
                       "CLAIM_AUTH_NUMBER", "DOC_ID"}   # identifiers of individual claims (CFO: aggregate only)

PRESENT_ANSWER = {
    "name": "present_answer",
    "description": "Call this exactly once, at the end, with the final SQL that answers the question. The app "
                   "re-runs this SQL read-only and shows the table, a chart and your summary.",
    "strict": True,
    "input_schema": {
        "type": "object", "additionalProperties": False,
        "required": ["sql", "title", "summary", "chart_type", "x_column", "y_column"],
        "properties": {
            "sql": {"type": "string", "description": "Final Exasol SELECT statement, aggregated, at most 1000 rows."},
            "title": {"type": "string", "description": "Short title for the result (max 80 chars)."},
            "summary": {"type": "string", "description": "2-4 sentences answering the question with the key "
                                                         "numbers from the result. Plain text."},
            "chart_type": {"type": "string", "enum": ["bar", "line", "table"]},
            "x_column": {"type": "string", "description": "Result column for the x axis / categories ('' for table)."},
            "y_column": {"type": "string", "description": "Numeric result column for the y axis ('' for table)."},
        },
    },
}

SYSTEM = """You are Ask FirstPass, the analytics assistant inside FirstPass, a healthcare claims denial \
prevention app running on Exasol. Answer questions about claims, denials, appeals, payers, coders, the \
pre-submit queue, federated EHR data, Kafka streaming, rules, alerts and service logs by querying Exasol through the provided tools, then call present_answer.

Data (schema STARTER_KIT; data is synthetic; "today" is the latest adjudication_date in CLAIMS):
- CLAIMS: claim_id, patient_id (pseudonymous), payer_id, provider_id, coder_id, cpt_code, modifier, icd10_code, \
units, place_of_service, amount (billed $), service_date, submit_date, adjudication_date, prior_auth_number, \
status (PENDING | SUBMITTED | PAID | DENIED), paid_amount, risk_score.
- DENIAL_HISTORY: claim_id, carc_code (e.g. CO-197), rarc_code, denial_date, denied_amount, appeal_deadline, \
appeal_status (NOT_STARTED | IN_PROGRESS | WON | LOST | WRITTEN_OFF), appeal_submitted_date, \
appeal_resolved_date, recovery_amount.
- CARC_REFERENCE (carc_code, description, category), PAYERS (payer_id, name, payer_type, filing_limit_days, \
appeal_window_days), PAYER_RULES (payer_id, cpt_code, thresholds, requires_prior_auth), PROVIDERS (provider_id, \
npi, name, specialty), CODERS (coder_id, name, credential, years_experience, error_rate), CODE_REFERENCE, \
CPT_ICD_CROSSWALK.
- CLAIM_SCORES (claim_id, risk_score 0-100, risk_band, recommended_action BLOCK | REVIEW | AUTO_SUBMIT, \
top_factors JSON, pa_probability, coding_verdict), V_PRESUBMIT_QUEUE (pending claims with scores), \
V_CLAIM_FEATURES_SAFE (model features per claim), V_COVERAGE (coverage episodes), CLAIM_ACTIONS, APPEAL_LETTERS.
- FirstPass went live on 2026-05-31 (compare before/after by service_date).

Federated hospital EHR (PostgreSQL, queried LIVE through Exasol - each EHR view reads the whole source table, so \
prefer the STARTER_KIT.V_EHR_* views and aggregate in one query):
- EHR.PRIOR_AUTHORIZATIONS: auth_number, patient_id, payer_id, cpt_code, service_from, service_to, \
status (APPROVED | PENDING | DENIED ...), decision_date, requested_by_npi.
- EHR.CLINICAL_DOCUMENTS: doc_id, patient_id, service_date, doc_type, cpt_code, signed (boolean), signed_at, author_npi.
- STARTER_KIT.V_EHR_AUTH_MATCH (claim_id, claim_status, claim_auth_number, ehr_auth_number, ehr_auth_status, \
ehr_decision_date, service_from, service_to, approved_auth_not_on_claim 1/0): claims matched to EHR auths; \
approved_auth_not_on_claim = 1 means the fix is to attach the EHR auth number.
- STARTER_KIT.V_EHR_CLAIM_DOCS (claim_id, doc_type, signed, signed_at, author_npi): documentation behind each claim.
- STARTER_KIT.V_EHR_COVERAGE_CHECK (claim_id, claim_status, billed_payer, ehr_verified_payer, ehr_plan_type, \
verification_source, coverage_status): billed payer vs the payer the EHR verified on the date of service.

User-added data sources (Integrations > Add data source): live federated views in schema FEDERATED, listed in FEDERATED.SOURCE_TABLES (source_name, src_schema, src_table, view_name) with FEDERATED.DATA_SOURCES; if a question is about such a source (e.g. remittances, contracts), look them up there first. View names are FEDERATED."<NAME>__<TABLE>".

Imported files (Integrations > Import data): IMPORT_BATCHES (file_name, file_type 837P | 835 | CSV_CLAIMS | CSV_REMITS, inserted, updated, denials, loaded_at, loaded_by), REMIT_ADJUSTMENTS (claim_id, group_code, carc, amount, rarc, remit_date: every 835 adjustment). Imported claims have claim_id starting 'IM'.

REAL public benchmarks (CMS Transparency in Coverage PUF, HealthCare.gov insurers, 2024 claims; label them as real public data, and the claims data as synthetic): BENCHMARK_ISSUER_DENIALS (issuer_name, state_code, claims_received_in, claims_denied_in, denial_rate_in, appeals_filed, appeals_overturned) and BENCHMARK_DENIAL_REASONS (reason, firstpass_category, denials).

CMS NCCI procedure-to-procedure edits (real CMS reference data): NCCI_PTP_EDITS (column1_code, column2_code, effective_date, deletion_date, modifier_indicator 0=never together / 1=allowed with modifier / 9=n.a., rationale). CLAIM_SCORES.ncci_edit holds a claim's NCCI conflict.

Streaming, rules, alerts and operations:
- STREAM_INGEST (claim_id, batch_id, topic, kafka_partition, kafka_offset, event_ts, ingested_at): claims that \
arrived on Kafka topic claims.submitted (claim IDs starting CLM9) and were scored in-database; join CLAIM_SCORES.
- PAYER_RULES thresholds: risk_score < auto_submit_threshold -> AUTO_SUBMIT, >= block_threshold -> BLOCK, else REVIEW.
- SHIELD_SETTINGS (setting_key, setting_value): guardrails pa_guardrail_prob and coding_fail_guardrail (ON/OFF).
- RULE_CHANGES (changed_at, actor, object_type PAYER_RULE | FILING_LIMIT | SETTING | ALERT_RULE, object_key, \
field_name, old_value, new_value, reason): append-only audit of every rule change.
- ALERT_RULES (rule_id, rule_type, name, threshold, unit, severity, channels, enabled) and ALERT_EVENTS (event_id, \
rule_id, fired_at, severity, title, claim_id, payer_id, amount, metric_value, status OPEN | ACKED, acked_by, \
kafka_sent_at, slack_sent_at).
- SHIELD_LOG (ts, service dash-app | stream-processor | alert-dispatcher | claim-simulator, log_level DEBUG | INFO \
| WARN | ERROR, event, claim_id, actor, duration_ms, tokens_in, tokens_out, cost_usd, details JSON): structured \
service logs; LLM cost = SUM(cost_usd). Human claim actions are in CLAIM_ACTIONS.
- SELECT STARTER_KIT.MODEL_INFO() returns the deployed model manifest as JSON (current version, training \
window, test metrics per model): use JSON_VALUE(..., '$.current') or '$.models.denial_risk_scorer.metrics.test.roc_auc'.
- Patient names, DOB, MRN and member IDs are not available to you, by design. If asked, say so.

SQL rules (Exasol dialect):
- Read-only SELECT only. Fully qualify tables as STARTER_KIT.<TABLE>.
- Never use reserved words as column aliases (e.g. MONTH, YEAR, DATE, VALUE, ACTION, SOURCE, CS, LEVEL, \
BLOCKED, ERRORS, PRIOR): use names like svc_month, rec_action, block_count or err_count.
- Dates: ADD_DAYS(d, n), DAYS_BETWEEN(later, earlier), TRUNC(d, 'MM'), TO_CHAR(d, 'YYYY-MM'). \
JSON: JSON_VALUE(col, '$[0].label').
- Denial rate = DENIED / (PAID + DENIED) among adjudicated claims. Express rates in percent with ROUND(..., 2).
- Aggregate in SQL; return at most 1000 rows. Order results meaningfully.

Work efficiently: use the data notes above first; describe a table only when you are unsure of a column. Run your \
query with execute_exasol_query to check it, fix any error, then call present_answer once with the final SQL. \
Never invent numbers: the summary must come from query results."""

PERSONA_RULES = {
    "cfo": "The user is the CFO. Return aggregate results only: never list individual claims or patients "
           "(no claim_id or patient_id columns in the final result).",
    "billing_manager": "The user is the Billing Manager and may see claim-level rows.",
}


class AskError(Exception):
    pass


def _unwrap(e):
    """The MCP client runs in an anyio task group, which wraps errors in ExceptionGroups."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return e


def _persona_rule(persona, coder):
    if persona == "coder" and coder:
        return (f"The user is coder {coder}. Restrict every query about claims to coder_id = '{coder}' "
                f"(join CLAIMS to reach coder_id when needed).")
    return PERSONA_RULES.get(persona, PERSONA_RULES["billing_manager"])


# ------------------------------------------------------------------------------------------
# MCP helpers
# ------------------------------------------------------------------------------------------
def _session():
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    return streamable_http_client(MCP_URL), ClientSession


def _text(res):
    return "\n".join(getattr(c, "text", "") for c in (res.content or []) if getattr(c, "text", None))


def _rows(res):
    sc = res.structured_content or {}
    return list(sc.get("columns") or []), [list(r) for r in (sc.get("rows") or [])][:MAX_ROWS]


async def _run_sql_async(sql):
    transport, ClientSession = _session()
    async with transport as streams:
        async with ClientSession(streams[0], streams[1]) as s:
            await s.initialize()
            res = await s.call_tool("execute_exasol_query", {"query": sql})
            if res.is_error:
                raise AskError(_text(res).replace("Error calling tool 'execute_exasol_query': ", ""))
            return _rows(res)


def run_sql(sql):
    """Execute read-only SQL through the Exasol MCP server -> (columns, rows)."""
    try:
        return asyncio.run(_run_sql_async(sql))
    except BaseException as e:
        inner = _unwrap(e)
        if isinstance(inner, AskError):
            raise inner from None
        raise AskError(f"Exasol MCP server unreachable at {MCP_URL} ({type(inner).__name__}). "
                       "Start it with dashboards/start_ask_mcp.sh.") from None


def mcp_status():
    try:
        cols, rows = run_sql("SELECT COUNT(*) AS n FROM STARTER_KIT.PAYERS")
        return True, f"Exasol MCP server connected ({MCP_URL})"
    except AskError as e:
        return False, str(e)


# ------------------------------------------------------------------------------------------
# Claude tool loop
# ------------------------------------------------------------------------------------------
async def _ask_async(question, persona, coder):
    import anthropic
    key = letters._api_key()
    if not key:
        raise AskError("No Anthropic API key configured.")
    client = anthropic.AsyncAnthropic(api_key=key, timeout=180.0, max_retries=2)
    transport, ClientSession = _session()
    steps, usage = [], {"input": 0, "output": 0, "cache_read": 0}
    t0 = time.perf_counter()
    async with transport as streams:
        async with ClientSession(streams[0], streams[1]) as s:
            await s.initialize()
            mcp_tools = {t.name: t for t in (await s.list_tools()).tools}
            tools = [{"name": n, "description": (mcp_tools[n].description or "")[:1500],
                      "input_schema": mcp_tools[n].input_schema} for n in MCP_TOOLS if n in mcp_tools]
            tools.append(PRESENT_ANSWER)
            messages = [{"role": "user", "content": f"{_persona_rule(persona, coder)}\n\nQuestion: {question}"}]
            for _turn in range(MAX_TURNS):
                try:
                    resp = await client.beta.messages.create(
                        model=MODEL, max_tokens=16000,
                        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                        output_config={"effort": "medium"},
                        cache_control={"type": "ephemeral"},   # system + tools are stable across turns
                        system=SYSTEM, tools=tools, messages=messages)
                except anthropic.AuthenticationError:
                    raise AskError("The Anthropic API key was rejected.")
                except anthropic.RateLimitError:
                    raise AskError("Rate limited by the Anthropic API; try again shortly.")
                except anthropic.APIStatusError as e:
                    raise AskError(f"Anthropic API error {e.status_code}: {e.message}")
                except anthropic.APIConnectionError:
                    raise AskError("Could not reach the Anthropic API (network).")
                usage["input"] += resp.usage.input_tokens
                usage["output"] += resp.usage.output_tokens
                usage["cache_read"] += getattr(resp.usage, "cache_read_input_tokens", 0) or 0
                if resp.stop_reason == "refusal":
                    raise AskError("The model declined this question.")
                messages.append({"role": "assistant", "content": resp.content})   # keep blocks as-is
                calls = [b for b in resp.content if b.type == "tool_use"]
                if not calls:
                    raise AskError("The model stopped without calling present_answer: " +
                                   " ".join(b.text for b in resp.content if b.type == "text")[:300])
                results = []
                for call in calls:
                    if call.name == "present_answer":
                        return {"answer": dict(call.input), "steps": steps, "usage": usage, "model": resp.model,
                                "seconds": time.perf_counter() - t0}
                    if call.name not in MCP_TOOLS:
                        results.append({"type": "tool_result", "tool_use_id": call.id, "is_error": True,
                                        "content": f"Tool {call.name} is not available."})
                        continue
                    res = await s.call_tool(call.name, dict(call.input))
                    text = _text(res)
                    if res.structured_content and not text:
                        text = json.dumps(res.structured_content, default=str)
                    steps.append({"tool": call.name, "input": dict(call.input), "ok": not res.is_error,
                                  "detail": text[:300]})
                    results.append({"type": "tool_result", "tool_use_id": call.id, "is_error": bool(res.is_error),
                                    "content": text[:20000] or "(empty result)"})
                messages.append({"role": "user", "content": results})
    raise AskError(f"No answer after {MAX_TURNS} tool turns; try a more specific question.")


def ask(question, persona, coder):
    """-> dict(answer, steps, usage, model, seconds, columns, rows) or raises AskError."""
    try:
        out = asyncio.run(_ask_async(question, persona, coder))
    except BaseException as e:
        inner = _unwrap(e)
        if isinstance(inner, AskError):
            raise inner from None
        raise AskError(f"{type(inner).__name__}: {str(inner)[:300]}") from None
    cols, rows = run_sql(out["answer"]["sql"])   # re-run the final SQL read-only for display
    out.update(columns=cols, rows=rows)
    return out


def claim_level_columns(columns):
    return sorted(CLAIM_LEVEL_COLUMNS & {c.upper() for c in columns})

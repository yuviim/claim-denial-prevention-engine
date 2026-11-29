"""
Screen 3 - Claim Detail & Risk Breakdown.

  * exact TreeSHAP waterfall: model baseline -> this claim's risk, every factor group
    (STARTER_KIT.denial_risk_explain, same model + feature code as the scorer)
  * what-if: the live model re-run with only the fixed features changed, vs payer thresholds
  * remediation checklist (CARC prevented, estimated risk after, link to fix in the queue)
  * how this payer has treated this CPT before: denial rate, CARC mix, appeal outcomes, examples
  * claim facts + the individual model features that moved the score most
"""
import json
import math

import plotly.graph_objects as go
from dash import Input, Output, State, dcc, html, no_update

from ui import (INK, INK2, MUTED, STATUS, base_fig, card, error_box, num, risk_badge,
                scope_coder, status_chip, usd)

Q = "queries/claim_detail/"
RAISES, LOWERS, TOTAL = "#e34948", "#2a78d6", "#898781"     # diverging pair (red up / blue down) + neutral
SCENARIOS = {  # scenario -> (label, CARC it targets)
    "actual": ("Current claim", ""),
    "fix_pa": ("Attach prior auth", "CO-197"),
    "fix_coding": ("Fix diagnosis coding", "CO-11 / CO-50 / CO-16"),
    "fix_modifier": ("Fix RT/LT modifier", "CO-4"),
    "fix_eligibility": ("Bill the active payer", "CO-27"),
    "all_fixes": ("All fixes together", ""),
}
FEATURE_LABELS = {
    "days_to_submit": "Days from service to submission", "days_left_to_filing_limit": "Days left before filing limit",
    "is_filing_late": "Past timely filing limit", "filing_limit_days": "Payer filing limit (days)",
    "requires_prior_auth": "Payer requires prior auth", "has_prior_auth": "Auth number on file",
    "is_pa_missing": "Prior auth missing", "is_dx_cpt_valid": "Diagnosis supports the CPT",
    "is_invalid_icd": "Deleted / non-billable ICD-10", "laterality_required": "CPT needs RT/LT",
    "is_modifier_missing": "RT/LT modifier missing", "is_laterality_conflict": "Modifier contradicts diagnosis",
    "is_em_level5": "E/M level 5 (99215)", "is_low_value_procedure": "Arthroscopy for osteoarthritis",
    "is_eligibility_gap": "No coverage with billed payer on DOS", "copay": "Copay", "deductible_remaining":
    "Deductible remaining", "coder_years_experience": "Coder experience (years)", "coder_error_rate":
    "Coder audit error rate", "log_amount": "Billed amount (log $)", "is_high_dollar": "High-dollar claim (> $5K)",
    "units": "Units", "patient_age": "Patient age", "provider_id_te": "Provider denial history (training window)",
}
ONEHOT_LABELS = {"payer_id": "Payer", "payer_type": "Payer type", "cpt_code": "CPT", "specialty": "Specialty",
                 "plan_type": "Plan type", "place_of_service": "Place of service", "coder_credential": "Coder credential"}


def _sigmoid(z):
    return 1.0 / (1.0 + math.exp(-z))


def _logit(p):
    return math.log(p / (1 - p))


def _feature_text(feature, value):
    """Human label + value for one model feature."""
    if "__" in feature:
        col, cat = feature.split("__", 1)
        name = ONEHOT_LABELS.get(col, col)
        if cat == "__OTHER__":
            return f"{name}: other / rare", value or "—"
        same = (value or "").replace(" ", "_").replace("/", "_") == cat
        return f"{name} {'=' if same else '≠'} {cat.replace('_', ' ')}", value or "—"
    label = FEATURE_LABELS.get(feature, feature)
    if value in (None, "", "nan", "None"):
        return label, ("missing (no coverage on DOS)" if feature in ("copay", "deductible_remaining") else "missing")
    if feature.startswith("is_") or feature in ("requires_prior_auth", "has_prior_auth", "laterality_required"):
        return label, {"1": "yes", "0": "no"}.get(str(value), value or "—")
    if feature == "log_amount" and value not in (None, ""):
        return "Billed amount", usd(math.exp(num(value)))
    if feature == "coder_error_rate" and value not in (None, ""):
        return label, f"{num(value):.1%}"
    if feature == "provider_id_te" and value not in (None, ""):
        return label, str(value)
    return label, value if value not in (None, "") else "missing"


# ------------------------------------------------------------------------------------------
# Layout
# ------------------------------------------------------------------------------------------
def layout(params=None):
    claim = (params or {}).get("claim")
    return html.Div([
        dcc.Store(id="cd-claim", data=claim),
        html.Div([
            html.Div([html.Label("Claim", htmlFor="cd-pick"),
                      dcc.Dropdown(id="cd-pick", options=[], value=claim, placeholder="Pick a pending claim…",
                                   clearable=False, className="dd dd-wide")], className="filter"),
            html.Div(id="cd-links", className="filter-actions"),
        ], className="filters"),
        html.Div(id="cd-gate"),
        dcc.Loading(html.Div(id="cd-header"), type="dot", color=LOWERS),
        html.Div([
            card("Why this risk score", "Exact TreeSHAP path from a typical claim to this one, computed in Exasol",
                 dcc.Loading(html.Div(id="cd-waterfall"), type="dot", color=LOWERS)),
            card("What if we fix it?", "Live model re-run with only the fixed features changed",
                 dcc.Loading(html.Div(id="cd-whatif"), type="dot", color=LOWERS)),
        ], className="grid-2"),
        html.Div([
            card("Remediation checklist", "Ordered by risk reduction · apply fixes in the Pre-Submit Queue",
                 dcc.Loading(html.Div(id="cd-checklist"), type="dot", color=LOWERS)),
            card("How this payer treats this CPT", "Adjudicated history for the same payer × CPT",
                 dcc.Loading(html.Div(id="cd-similar"), type="dot", color=LOWERS)),
        ], className="grid-2"),
        html.Div([
            card("Model features that moved the score", "Largest individual contributions (log-odds)",
                 dcc.Loading(html.Div(id="cd-features"), type="dot", color=LOWERS)),
            card("Claim facts", "837P fields, coverage and coder context",
                 dcc.Loading(html.Div(id="cd-facts"), type="dot", color=LOWERS)),
        ], className="grid-2"),
    ])


# ------------------------------------------------------------------------------------------
# Renderers
# ------------------------------------------------------------------------------------------
def _header(f):
    status = f["STATUS"]
    chip = status_chip(f["REC_ACTION"]) if status == "PENDING" else html.Span(status, className="chip chip-neutral")
    outcome = None
    if status == "DENIED":
        outcome = html.Div(f"Adjudicated: DENIED · {f.get('DENIAL_CARC') or ''}", className="banner banner-warn")
    elif status == "PAID":
        outcome = html.Div("Adjudicated: PAID", className="banner banner-ok")
    return html.Section([
        html.Div([
            html.Div([risk_badge(f.get("RISK_SCORE"), big=True)]),
            html.Div([
                html.Div([html.Span(f["CLAIM_ID"], className="mono panel-id"), chip], className="panel-title"),
                html.Div(f"{f['PAYER']} · {usd(f['AMOUNT'])} billed · DOS {f['SERVICE_DATE']}"),
                html.Div(f"CPT {f['CPT']}{'-' + f['MODIFIER'] if f.get('MODIFIER') else ''} {f.get('CPT_DESC') or ''}",
                         className="mono-sm"),
                html.Div(f"ICD-10 {f['ICD']} {f.get('ICD_DESC') or ''}", className="mono-sm"),
                html.Div(f"Model {f.get('MODEL_VERSION')} · scored {f.get('SCORED_AT')} in Exasol · "
                         f"risk score = 100 × P(denial)", className="card-sub"),
            ], className="header-text"),
        ], className="detail-header"),
        html.Div(f["OVERRIDE_REASON"], className="banner banner-warn") if f.get("OVERRIDE_REASON") else None,
        outcome,
    ], className="card")


def _waterfall(rows):
    actual = [r for r in rows if r["SCENARIO"] == "actual"]
    base = next(r for r in actual if r["FEATURE"] == "__base__")
    groups = {}
    for r in actual:
        if r["FEATURE"] == "__base__":
            continue
        g = groups.setdefault(r["FEATURE_GROUP"], {"label": r["GROUP_LABEL"], "carc": r["CARC"], "z": 0.0})
        g["z"] += num(r["CONTRIBUTION"])
    ranked = sorted(groups.values(), key=lambda g: -abs(g["z"]))
    top, rest = ranked[:8], ranked[8:]
    steps = [(g["label"], g["z"], g["carc"]) for g in top]
    if rest:
        steps.append((f"{len(rest)} other factors", sum(g["z"] for g in rest), ""))

    z0 = num(base["CONTRIBUTION"])
    z = z0
    # Anchored at the model baseline: every bar starts where the previous one ended, and the
    # "This claim" total spans baseline -> result (no bar drawn from an arbitrary 50%).
    labels, xs, measures = ["Typical claim (baseline)"], [0.0], ["relative"]
    texts, hover = [f"{_sigmoid(z0):.1%}"], [f"Model baseline \u00b7 P(denial) {_sigmoid(z0):.1%}"]
    for label, dz, carc in steps:
        p0, p1 = _sigmoid(z), _sigmoid(z + dz)
        z += dz
        labels.append(label + (f"  ({carc})" if carc and carc != "-" else ""))
        xs.append(dz)
        measures.append("relative")
        texts.append(f"{(p1 - p0) * 100:+.1f} pp")
        hover.append(f"{(p1 - p0) * 100:+.1f} percentage points \u00b7 {dz:+.2f} log-odds")
    labels.append("This claim")
    xs.append(0)
    measures.append("total")
    texts.append(f"<b>{_sigmoid(z):.1%}</b>")
    hover.append(f"P(denial) {_sigmoid(z):.1%} \u00b7 risk score {_sigmoid(z) * 100:.1f}")

    path = [z0]
    for _, dz, _ in steps:
        path.append(path[-1] + dz)
    lo, hi = min(path) - 0.6, max(path) + 0.9
    ticks = [p for p in (0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.4, 0.6, 0.8, 0.9, 0.95, 0.98, 0.99, 0.995)
             if lo <= _logit(p) <= hi]
    fig = base_fig(56 + 34 * len(labels))
    fig.add_trace(go.Waterfall(
        orientation="h", y=labels, x=xs, measure=measures, base=z0, text=texts, textposition="outside",
        textfont=dict(color=INK2), hovertext=hover, hoverinfo="text", cliponaxis=False,
        increasing=dict(marker=dict(color=RAISES)), decreasing=dict(marker=dict(color=LOWERS)),
        totals=dict(marker=dict(color=TOTAL)), connector=dict(line=dict(color="#c3c2b7", width=1, dash="dot")),
    ))
    fig.update_xaxes(range=[lo, hi], tickvals=[_logit(p) for p in ticks],
                     ticktext=[f"{p:.0%}" if p >= 0.01 else f"{p:.1%}" for p in ticks],
                     title=dict(text="P(denial), log-odds scale", font=dict(size=11, color=MUTED)), showgrid=True,
                     gridcolor="#eeede8")
    fig.update_yaxes(autorange="reversed", tickfont=dict(color=INK2), showgrid=False)
    fig.update_layout(margin=dict(l=8, r=56, t=8, b=36))
    legend = html.Div([html.Span([html.Span(className="swatch", style={"background": RAISES}), "raises risk"]),
                       html.Span([html.Span(className="swatch", style={"background": LOWERS}), "lowers risk"]),
                       html.Span([html.Span(className="swatch", style={"background": TOTAL}), "baseline / result"])],
                      className="legend")
    return [legend, dcc.Graph(figure=fig, config={"displayModeBar": False})]


def _scenario_risks(rows):
    out = {}
    for r in rows:
        out[r["SCENARIO"]] = out.get(r["SCENARIO"], 0.0) + num(r["CONTRIBUTION"])
    return {s: _sigmoid(z) * 100 for s, z in out.items()}


def _route(score, auto, block):
    if auto is None or block is None:
        return "REVIEW"
    return "BLOCK" if score >= block else "AUTO_SUBMIT" if score < auto else "REVIEW"


def _whatif(risks, f):
    auto = num(f.get("AUTO_THRESHOLD"), None) if f.get("AUTO_THRESHOLD") is not None else None
    block = num(f.get("BLOCK_THRESHOLD"), None) if f.get("BLOCK_THRESHOLD") is not None else None
    order = [s for s in SCENARIOS if s in risks]
    if len(order) == 1:
        note = ("No automated fix applies to this claim. Its risk comes from factors that can't be corrected "
                "before submission (see the checklist).")
    else:
        note = "Estimates change only the affected features; applying the fix in the queue re-scores the real claim."
    labels = [SCENARIOS[s][0] for s in order]
    vals = [risks[s] for s in order]
    routes = [_route(v, auto, block) for v in vals]
    fig = base_fig(70 + 44 * len(order))
    if auto is not None:
        fig.add_vrect(x0=0, x1=auto, fillcolor="rgba(12,163,12,0.06)", line_width=0, layer="below")
        fig.add_vline(x=auto, line=dict(color=STATUS["AUTO_SUBMIT"]["color"], width=1, dash="dot"))
        fig.add_annotation(x=auto, y=1, yref="paper", text=f"✓ auto-submit < {auto:.0f}", showarrow=False,
                           xanchor="right", yanchor="bottom", xshift=-4, font=dict(size=11, color=INK2))
    if block is not None:
        fig.add_vrect(x0=block, x1=100, fillcolor="rgba(208,59,59,0.06)", line_width=0, layer="below")
        fig.add_vline(x=block, line=dict(color=STATUS["BLOCK"]["color"], width=1, dash="dot"))
        fig.add_annotation(x=block, y=1, yref="paper", text=f"⛔ block ≥ {block:.0f}", showarrow=False,
                           xanchor="left", yanchor="bottom", xshift=4, font=dict(size=11, color=INK2))
    fig.add_trace(go.Bar(
        x=vals, y=labels, orientation="h", cliponaxis=False,
        marker=dict(color=[TOTAL if s == "actual" else LOWERS for s in order], cornerradius=4),
        text=[f"{v:.0f} · {STATUS[r]['icon']} {STATUS[r]['label']}" for v, r in zip(vals, routes)],
        textposition="outside", textfont=dict(color=INK2),
        hovertemplate="%{y}: risk %{x:.1f}<extra></extra>",
    ))
    fig.update_xaxes(range=[0, 118], visible=False)
    fig.update_yaxes(autorange="reversed", showgrid=False, tickfont=dict(color=INK2))
    fig.update_layout(bargap=0.35, margin=dict(l=8, r=16, t=28, b=8))
    return [dcc.Graph(figure=fig, config={"displayModeBar": False}), html.P(note, className="card-sub")]


def _checklist(f, risks, queue_href):
    coding = json.loads(f.get("CODING_RESULT") or "{}")
    reasons = coding.get("reasons", [])
    items = []

    def item(title, detail, carc, scen=None, fixable=True):
        est = risks.get(scen) if scen else None
        items.append((-(risks.get("actual", 0) - est) if est is not None else 0, html.Li([
            html.Div([html.Span([html.Span("□ " if fixable else "⚑ ", className="check", **{"aria-hidden": "true"}),
                                 html.B(title)]),
                      html.Span(carc, className="carc")], className="factor-head"),
            html.Div(detail, className="fix"),
            html.Div(f"Estimated risk after: {risks['actual']:.0f} → {est:.0f}", className="est")
            if est is not None else None,
        ])))

    if int(num(f.get("FILING_LATE"))) == 1:
        item("Past the payer's timely filing limit",
             f"{abs(int(num(f.get('FILING_DAYS_LEFT'))))} days over the {int(num(f.get('FILING_LIMIT')))}-day limit. "
             "Attach proof of timely filing or a payer-delay exception, otherwise route to write-off review.",
             "CO-29", fixable=False)
    if "fix_pa" in risks:
        item("Attach the prior authorization", "Request the auth (X12 278) and add the number in REF*G1.", "CO-197",
             "fix_pa")
    if "fix_coding" in risks:
        detail = "; ".join(r["reason"] for r in reasons if r.get("severity") == "FAIL" and
                           r.get("rule") in ("INVALID_ICD", "UNKNOWN_ICD", "DX_CPT_MISMATCH")) or \
            "Code a billable diagnosis that supports this CPT."
        item("Correct the diagnosis code", detail, "CO-11 / CO-16", "fix_coding")
    if "fix_modifier" in risks:
        detail = "; ".join(r["reason"] for r in reasons if r.get("rule") in ("MODIFIER_MISSING", "LATERALITY_CONFLICT"))
        item("Fix the laterality modifier", detail or "Append RT/LT matching the diagnosis.", "CO-4", "fix_modifier")
    if "fix_eligibility" in risks:
        item("Bill the payer active on the date of service",
             "Run a 270/271 eligibility check; coverage with the billed payer had ended.", "CO-27", "fix_eligibility")
    for r in reasons:
        if r.get("severity") == "WARN" and r.get("rule") != "LEARNED_CODING_RISK":
            item("Strengthen medical-necessity documentation", r.get("reason", ""), "CO-50", fixable=False)
    if not items:
        return html.P("✓ No blocking issues. This claim is clean to submit.", className="card-sub")
    items.sort(key=lambda t: t[0])
    combined = None
    if "all_fixes" in risks:
        combined = html.Div([html.B("All fixes together: "),
                             f"{risks['actual']:.0f} \u2192 {risks['all_fixes']:.0f}. Risks compound, so fixing one "
                             "issue alone may not move the claim out of BLOCK."], className="banner banner-ok")
    return [html.Ul([li for _, li in items], className="checklist"), combined,
            dcc.Link("Apply fixes in the Pre-Submit Queue →", href=queue_href, className="btn btn-primary btn-link")
            if f["STATUS"] == "PENDING" else None]


def _similar(s, carcs, examples, payer, cpt, icd):
    if not s or not num(s.get("CLAIMS")):
        return html.P("No adjudicated history for this payer and CPT yet.", className="card-sub")
    n, d = int(num(s["CLAIMS"])), int(num(s["DENIED"]))
    ni, di = int(num(s["SAME_ICD_CLAIMS"])), int(num(s["SAME_ICD_DENIED"]))
    ad, aw = int(num(s["APPEALS_DECIDED"])), int(num(s["APPEALS_WON"]))
    stats = html.Div([
        html.Div([html.Div(f"{d / n:.0%}", className="stat-value"),
                  html.Div(f"denied · {d} of {n} {payer} {cpt} claims", className="kpi-detail")], className="stat"),
        html.Div([html.Div(f"{di / ni:.0%}" if ni else "—", className="stat-value"),
                  html.Div(f"denied with ICD-10 {icd} · {di} of {ni}", className="kpi-detail")], className="stat"),
        html.Div([html.Div(f"{aw / ad:.0%}" if ad else "—", className="stat-value"),
                  html.Div(f"appeals won · {aw} of {ad} · {usd(s['RECOVERED'])} recovered",
                           className="kpi-detail")], className="stat"),
    ], className="stats")
    carc_rows = [html.Tr([html.Td(r["CARC"], className="mono"), html.Td(r["CATEGORY"]),
                          html.Td(f"{int(num(r['DENIALS']))}", className="num"),
                          html.Td(f"{num(r['WON']) / num(r['DECIDED']):.0%} won" if num(r["DECIDED"]) else "—",
                                  className="num")]) for r in carcs]
    ex_rows = [html.Tr([html.Td(r["CLAIM_ID"], className="mono"), html.Td(r["DENIAL_DATE"], className="mono"),
                        html.Td(f"{r['ICD']}{' ' + r['MODIFIER'] if r.get('MODIFIER') else ''}", className="mono"),
                        html.Td(f"{r['CARC']}{' / ' + r['RARC'] if r.get('RARC') else ''}", className="mono"),
                        html.Td(r["APPEAL_STATUS"].replace("_", " ").title()),
                        html.Td(usd(r["RECOVERED"]) if num(r["RECOVERED"]) else "—", className="num")])
               for r in examples]
    return [stats,
            html.H3("Denial reasons", className="sub-h"),
            html.Table([html.Thead(html.Tr([html.Th(h) for h in ("CARC", "Category", "Denials", "Appeals")])),
                        html.Tbody(carc_rows)], className="worklist compact"),
            html.H3("Recent denials", className="sub-h"),
            html.Div(html.Table([html.Thead(html.Tr([html.Th(h) for h in ("Claim", "Denied", "ICD / mod", "CARC / RARC",
                                                                          "Appeal", "Recovered")])),
                                 html.Tbody(ex_rows)], className="worklist compact"), className="table-wrap")]


def _features(rows):
    actual = [r for r in rows if r["SCENARIO"] == "actual" and r["FEATURE"] != "__base__"]
    actual.sort(key=lambda r: -abs(num(r["CONTRIBUTION"])))
    top = actual[:12]
    peak = max((abs(num(r["CONTRIBUTION"])) for r in top), default=1) or 1
    body = []
    for r in top:
        label, value = _feature_text(r["FEATURE"], r.get("FEATURE_VALUE"))
        c = num(r["CONTRIBUTION"])
        body.append(html.Tr([
            html.Td(label), html.Td(str(value), className="mono"),
            html.Td(html.Div([html.Div(className="contrib-fill",
                                       style={"width": f"{abs(c) / peak * 100:.0f}%",
                                              "background": RAISES if c > 0 else LOWERS,
                                              "marginLeft": "50%" if c > 0 else f"{50 - abs(c) / peak * 50:.0f}%"}),
                              ], className="contrib-bar"), className="contrib-cell"),
            html.Td(f"{c:+.2f}", className="num", style={"color": INK}),
        ]))
    return html.Table([html.Thead(html.Tr([html.Th("Feature"), html.Th("Value"),
                                           html.Th(["◀ lowers · raises ▶"]), html.Th("log-odds")])),
                       html.Tbody(body)], className="worklist compact features")


def _facts(f):
    pairs = [
        ("Status", f["STATUS"]), ("Date of service", f["SERVICE_DATE"]), ("Submitted", f.get("SUBMIT_DATE") or "not yet"),
        ("Payer", f"{f['PAYER']} ({str(f['PAYER_TYPE']).replace('_', ' ').lower()})"),
        ("Plan", f.get("PLAN_TYPE") or "no active coverage with this payer"),
        ("Copay / deductible left", f"{usd(f.get('COPAY'))} / {usd(f.get('DEDUCTIBLE_REMAINING'))}"
         if f.get("PLAN_TYPE") else "—"),
        ("Place of service", f.get("POS")), ("Billed", usd(f["AMOUNT"])),
        ("Prior auth", f.get("PA_NUMBER") or ("missing (required)" if int(num(f.get("REQ_PA"))) == 1 else "not required")),
        ("Provider", f"{f['PROVIDER']} · NPI {f['NPI']}"), ("Specialty", f["SPECIALTY"]),
        ("Coder", f"{f.get('CODER_NAME')} ({f.get('CODER_CREDENTIAL')}, {int(num(f.get('CODER_YEARS')))} yrs, "
                  f"{num(f.get('CODER_ERROR_RATE')):.1%} audit errors)"),
        ("Days to submit", f"{int(num(f.get('DAYS_TO_SUBMIT')))} of {int(num(f.get('FILING_LIMIT')))} allowed"),
        ("Patient age", f"{int(num(f.get('PATIENT_AGE')))}"),
        ("Routing thresholds", f"auto-submit < {num(f.get('AUTO_THRESHOLD')):.0f} · block ≥ "
                               f"{num(f.get('BLOCK_THRESHOLD')):.0f} (payer × CPT rule)"),
    ]
    return html.Dl([x for k, v in pairs for x in (html.Dt(k), html.Dd(str(v)))], className="facts")


# ------------------------------------------------------------------------------------------
# Callbacks
# ------------------------------------------------------------------------------------------
def register(app, db):
    has_error = db.has_error
    base = db.base

    @app.callback(Output("cd-pick", "options"), Output("cd-pick", "value"), Input("persona", "value"),
                  Input("coder", "value"), State("cd-claim", "data"))
    def pick_list(persona, coder, current):
        rows = db.rows(Q + "pick_list.sql", coder=scope_coder(persona, coder))
        opts = [] if has_error(rows) else [{"label": r["OPT_LABEL"], "value": r["OPT_VALUE"]} for r in rows]
        if current and current not in {o["value"] for o in opts}:
            opts.insert(0, {"label": current, "value": current})   # deep link to a non-pending claim
        if not current and opts:                                    # never open empty: riskiest claim first
            current = opts[0]["value"]
        return opts, current

    @app.callback(Output("url", "search"), Input("cd-pick", "value"), State("cd-claim", "data"),
                  prevent_initial_call=True)
    def pick(value, current):
        return no_update if not value or value == current else f"?claim={value}"

    @app.callback(Output("cd-gate", "children"), Output("cd-header", "children"), Output("cd-facts", "children"),
                  Output("cd-similar", "children"), Output("cd-links", "children"),
                  Output("cd-waterfall", "children"), Output("cd-whatif", "children"),
                  Output("cd-checklist", "children"), Output("cd-features", "children"),
                  Input("cd-claim", "data"), Input("persona", "value"), Input("coder", "value"))
    def render(claim, persona, coder):
        empty = [None] * 9
        if not claim:
            empty[0] = html.Div([html.H2("Pick a claim"),
                                 html.P("Choose a pending claim above, or open one from the Pre-Submit Queue.",
                                        className="card-sub")], className="card placeholder")
            return empty
        f = db.row(Q + "facts.sql", claim_id=claim)
        if has_error(f):
            empty[0] = error_box(f["_error"])
            return empty
        if not f:
            empty[0] = html.Div(f"Claim {claim} was not found.", className="banner banner-warn")
            return empty
        if persona == "coder" and coder and f.get("CODER_ID") != coder:
            empty[0] = html.Div(f"{claim} is assigned to coder {f.get('CODER_ID')}, not to you.",
                                className="banner banner-warn")
            return empty
        queue_href = f"{base}queue?claim={claim}"
        links = [dcc.Link("Open in Pre-Submit Queue →", href=queue_href, className="btn")] \
            if f["STATUS"] == "PENDING" else []

        s = db.row(Q + "similar_summary.sql", claim_id=claim)
        carcs = db.rows(Q + "similar_carc.sql", claim_id=claim)
        examples = db.rows(Q + "similar_examples.sql", claim_id=claim)
        similar = (error_box((s if has_error(s) else (carcs[0] if has_error(carcs) else examples[0]))["_error"])
                   if has_error(s) or has_error(carcs) or has_error(examples)
                   else _similar(s, carcs, examples, f["PAYER"], f["CPT"], f["ICD"]))

        ex = db.rows(Q + "explain.sql", claim_id=claim)
        if has_error(ex) or not ex:
            msg = error_box(ex[0]["_error"]) if has_error(ex) else html.P("No explanation available.")
            return None, _header(f), _facts(f), similar, links, msg, msg, msg, msg
        risks = _scenario_risks(ex)
        return (None, _header(f), _facts(f), similar, links, _waterfall(ex), _whatif(risks, f),
                _checklist(f, risks, queue_href), _features(ex))

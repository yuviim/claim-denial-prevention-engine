"""
Screen 2 - Pre-Submit Scoring Queue.

Every PENDING claim, scored in-database by the PYSHIELD UDFs. Select a claim to see why it is
risky, apply a fix (re-scored inside Exasol in ~2s), then Submit / Approve / Hold.

All writes go through actions/*.sql -> STARTER_KIT.shield_claim_action / shield_bulk_submit /
shield_score_claims, where the business rules live (BLOCK can never be submitted, REVIEW needs
a reviewer note, fixes are validated). The UI only mirrors those rules to disable buttons.
"""
import json
import re

import dash_ag_grid as dag
from dash import ALL, Input, Output, Patch, State, ctx, dcc, html, no_update

from ui import (LOADER, PERSONAS, STATUS, actor, error_box, num, risk_badge, scope_coder, status_chip, usd)

Q = "queries/queue/"
ROUTES = [("ALL", "All"), ("BLOCK", "⊘ Block"), ("REVIEW", "⚠ Review"), ("AUTO_SUBMIT", "✓ Auto-submit")]
LEGACY_ICD_HINT = re.compile(r"^[A-Z]\d{2}\.\d$")  # e.g. M54.5 / K21.0 -> look for a billable child code

COLUMNS = [
    # Claim: imported claims get a small "file" tag; the original claim number is in the tooltip and searchable
    {"field": "CLAIM_ID", "headerName": "Claim", "pinned": "left", "width": 150, "cellClass": "mono",
     "cellClassRules": {"imported": "params.data.SOURCE_REF"},
     "tooltipValueGetter": {"function": "params.data.SOURCE_REF ? 'Imported · source claim # ' + "
                                        "params.data.SOURCE_REF : null"}},
    {"field": "REC_ACTION", "headerName": "Route", "width": 124,
     "valueFormatter": {"function": "({BLOCK: '⊘ Block', REVIEW: '⚠ Review', "
                                    "AUTO_SUBMIT: '✓ Auto-submit'})[params.value] || params.value"},
     "cellClassRules": {"route-block": "params.value == 'BLOCK'", "route-review": "params.value == 'REVIEW'",
                        "route-auto": "params.value == 'AUTO_SUBMIT'"}},
    {"field": "RISK_SCORE", "headerName": "Risk", "width": 92, "type": "rightAligned", "sort": None,
     "valueFormatter": {"function": "params.value == null ? '' : d3.format('.0f')(params.value)"},
     # number on top, a thin bar underneath (length = risk), track in light grey
     "cellStyle": {"function": "({backgroundImage: 'linear-gradient(#3f3f46, #3f3f46), linear-gradient(#ececee, #ececee)', "
                               "backgroundRepeat: 'no-repeat', backgroundPosition: '14px calc(100% - 6px), 14px calc(100% - 6px)', "
                               "backgroundSize: 'calc((100% - 28px) * ' + (params.value || 0) / 100 + ') 3px, calc(100% - 28px) 3px', "
                               "fontWeight: 600})"}},
    {"field": "AMOUNT", "headerName": "Billed", "width": 100, "type": "rightAligned",
     "valueFormatter": {"function": "d3.format('$,.0f')(params.value)"}},
    # Why flagged: the hard-rule guardrail when one fired, otherwise the model's top risk factor - never blank
    {"headerName": "Why flagged", "colId": "WHY", "flex": 1, "minWidth": 260, "tooltipField": "OVERRIDE_REASON",
     "valueGetter": {"function": "params.data.GUARDRAIL ? '⛨ ' + params.data.GUARDRAIL : "
                                 "(params.data.TOP_FACTOR || '')"},
     "cellClassRules": {"why-guardrail": "params.data.GUARDRAIL"},
     "headerTooltip": "⛨ = a hard rule (CMS NCCI edit, coding edit, payer prior-auth rule) set the route; "
                      "otherwise the model's top risk factor"},
    {"field": "PAYER", "headerName": "Payer", "width": 160},
    {"headerName": "CPT", "colId": "CPT", "width": 88, "cellClass": "mono",
     "valueGetter": {"function": "params.data.CPT + (params.data.MODIFIER ? '-' + params.data.MODIFIER : '')"}},
    {"field": "ICD", "headerName": "ICD-10", "width": 88, "cellClass": "mono"},
    {"field": "CODING", "headerName": "Coding", "width": 90,
     "valueFormatter": {"function": "({FAIL: '✗ Fail', WARN: '⚠ Warn', PASS: '✓ Pass'})"
                                    "[params.value] || '—'"},
     "cellClassRules": {"coding-fail": "params.value == 'FAIL'", "coding-warn": "params.value == 'WARN'"}},
    {"field": "PA_PROB", "headerName": "PA need", "width": 88, "type": "rightAligned",
     "valueFormatter": {"function": "params.value == null ? '—' : d3.format('.0%')(params.value)"},
     "cellClassRules": {"pa-alert": "params.value >= 0.5 && params.data.HAS_PA == 0"}},
    {"field": "FILING_DAYS_LEFT", "headerName": "Filing days", "width": 100, "type": "rightAligned",
     "cellClassRules": {"late": "params.value < 15"}},
    {"field": "SERVICE_DATE", "headerName": "DOS", "width": 104},
    {"field": "LAST_ACTION", "headerName": "Last action", "width": 124,
     "valueFormatter": {"function": "params.value ? params.value.replace('FIX_', 'Fixed ').replace('_', ' ')"
                                    ".toLowerCase().replace(/^./, c => c.toUpperCase()) : '—'"},
     "cellClassRules": {"cell-muted": "!params.value"}},
    {"field": "SPECIALTY", "headerName": "Specialty", "width": 160},
    {"field": "CODER_ID", "headerName": "Coder", "width": 88},
    # hidden, but kept for search (quick filter includes hidden columns)
    {"field": "SOURCE_REF", "hide": True}, {"field": "GUARDRAIL", "hide": True},
    {"field": "TOP_FACTOR", "hide": True},
]


# ------------------------------------------------------------------------------------------
# Layout
# ------------------------------------------------------------------------------------------
def layout(params=None):
    return html.Div([
        dcc.Store(id="q-version", data=0),
        dcc.Store(id="q-selected", data=(params or {}).get("claim")),   # deep link: /queue?claim=CLM...
        html.Div([
            html.Div([html.Label("Route", htmlFor="q-route"),
                      dcc.RadioItems(id="q-route", options=[{"label": l, "value": v} for v, l in ROUTES],
                                     value=_initial_route(params), inline=True, className="seg")], className="filter"),
            html.Div([html.Label("Payer", htmlFor="q-payer"),
                      dcc.Dropdown(id="q-payer", options=[], value=None, placeholder="All payers",
                                   className="dd")], className="filter filter-payer"),
            html.Div([html.Label("Search", htmlFor="q-search"),
                      dcc.Input(id="q-search", type="search", placeholder="Claim, source #, payer, code, NCCI…",
                                debounce=False, className="input")], className="filter"),
            html.Div([
                html.Button("↻ Re-score queue", id="q-rescore", n_clicks=0, className="btn",
                            title="EXECUTE SCRIPT shield_score_claims('PENDING') - all three UDFs, ~7s"),
                html.Button("Submit clean claims", id="q-bulk", n_clicks=0, className="btn btn-primary"),
            ], className="filter-actions"),
        ], className="filters"),
        html.Div([
            html.Span(id="q-bulk-text"),
            html.Button("Confirm submit", id="q-bulk-yes", n_clicks=0, className="btn btn-primary"),
            html.Button("Cancel", id="q-bulk-no", n_clicks=0, className="btn"),
        ], id="q-bulk-confirm", className="banner banner-confirm", style={"display": "none"}),
        dcc.Loading(html.Div(id="q-msg", role="status", **{"aria-live": "polite"}), **LOADER),
        html.Div(id="q-summary", className="tiles tiles-5"),
        html.Div([
            html.Section([
                dag.AgGrid(
                    id="q-grid", rowData=[], columnDefs=COLUMNS,
                    defaultColDef={"sortable": True, "resizable": True, "filter": True},
                    getRowId="params.data.CLAIM_ID",
                    dashGridOptions={
                        "rowSelection": {"mode": "singleRow", "checkboxes": False, "enableClickSelection": True},
                        "rowHeight": 38, "headerHeight": 36, "tooltipShowDelay": 300, "includeHiddenColumnsInQuickFilter": True,
                        "suppressCellFocus": False, "overlayNoRowsTemplate": "No pending claims in this view",
                    },
                    style={"height": "640px", "width": "100%"},
                ),
            ], className="card grid-card"),
            html.Aside(id="q-panel", className="card panel", children=_empty_panel()),
        ], className="queue-split"),
    ])


def _initial_route(params):
    """Deep link from Command Center: /queue?route=BLOCK|REVIEW|AUTO_SUBMIT"""
    r = ((params or {}).get("route") or "ALL").upper()
    return r if r in dict(ROUTES) else "ALL"


def _empty_panel():
    return html.Div([html.H2("Select a claim"),
                     html.P("Click any row to see why it is risky, apply a fix, and submit it.",
                            className="card-sub")], className="panel-empty")


# ------------------------------------------------------------------------------------------
# Panel rendering
# ------------------------------------------------------------------------------------------
def _section(title, *children, hidden=False):
    return html.Div([html.H3(title), *children], className="panel-section",
                    style={"display": "none"} if hidden else None)


def _factors(top):
    if not top:
        return html.P("No material risk factors.", className="card-sub")
    peak = max(num(f.get("impact")) for f in top) or 1
    items = []
    for f in top:
        items.append(html.Li([
            html.Div([html.Span(f.get("label", "")), html.Span(f.get("carc", ""), className="carc")],
                     className="factor-head"),
            html.Div(html.Div(className="factor-bar-fill",
                              style={"width": f"{max(num(f.get('impact')) / peak, 0.06) * 100:.0f}%"}),
                     className="factor-bar", title=f"+{num(f.get('impact')):.2f} log-odds (TreeSHAP)"),
            html.Div(f.get("fix", ""), className="fix"),
        ]))
    return html.Ol(items, className="factors")


def _history(hist):
    if not isinstance(hist, list) or not hist or "_error" in hist[0]:
        return html.P("No actions yet.", className="card-sub")
    items = []
    for h in hist:
        change = ""
        if h.get("FIELD") and h["FIELD"] != "hold":
            change = f"{h['FIELD']}: {h.get('OLD_VALUE') or 'none'} → {h.get('NEW_VALUE')}"
        risk = ""
        if h.get("RISK_AFTER") is not None and num(h.get("RISK_BEFORE")) != num(h.get("RISK_AFTER")):
            risk = f" · risk {num(h['RISK_BEFORE']):.0f} → {num(h['RISK_AFTER']):.0f}"
        who = str(h.get("ACTOR")) + (f" — {h['NOTE']}" if h.get("NOTE") else "")
        items.append(html.Li([html.Span(h.get("AT_TS"), className="mono-sm"), " ", html.B(h.get("ACTION_TYPE")),
                              " ", change, risk, html.Div(who, className="card-sub")]))
    return html.Ul(items, className="history")


def _render_panel(d, icd_opts, hist, persona, base=""):
    p = PERSONAS.get(persona, PERSONAS["billing_manager"])
    top = json.loads(d.get("TOP_FACTORS") or "[]")
    coding = json.loads(d.get("CODING_RESULT") or "{}")
    reasons = coding.get("reasons", [])
    rules = {r.get("rule") for r in reasons}
    status, route = d.get("STATUS"), d.get("REC_ACTION")
    pending = status == "PENDING"
    icd = d.get("ICD") or ""
    valid_codes = [o["CODE"] for o in icd_opts] if isinstance(icd_opts, list) else []

    # ---- which fixes apply (the Lua script re-validates every one) ----
    show_icd = bool(rules & {"INVALID_ICD", "UNKNOWN_ICD", "DX_CPT_MISMATCH"}) and pending
    suggested_icd = next((c for c in valid_codes if LEGACY_ICD_HINT.match(icd) and c.startswith(icd) and c != icd),
                         None)
    show_mod = bool(rules & {"MODIFIER_MISSING", "LATERALITY_CONFLICT"}) and pending
    expected_mod = {"1": "RT", "2": "LT"}.get(icd[5:6]) if re.fullmatch(r"M17\.1[12]", icd) else None
    pa_needed = int(num(d.get("REQ_PA"))) == 1 or num(d.get("PA_PROB")) >= 0.5
    show_pa = pending and pa_needed and not d.get("PA_NUMBER")
    show_payer = (pending and int(num(d.get("ELIG_GAP"))) == 1 and d.get("ACTIVE_PAYER")
                  and d.get("ACTIVE_PAYER") != d.get("PAYER_ID"))
    any_fix = show_icd or show_mod or show_pa or show_payer
    late = int(num(d.get("FILING_LATE"))) == 1

    header = html.Div([
        html.Div([html.Span(d["CLAIM_ID"], className="mono panel-id"), status_chip(route) if pending else
                  html.Span(status, className="chip chip-neutral")], className="panel-title"),
        html.Div([risk_badge(d.get("RISK_SCORE"), big=True),
                  html.Div([html.Div(f"{d.get('PAYER')} · {usd(d.get('AMOUNT'))} billed"),
                            html.Div(f"CPT {d.get('CPT')}{'-' + d['MODIFIER'] if d.get('MODIFIER') else ''} "
                                     f"· ICD-10 {icd} · DOS {d.get('SERVICE_DATE')}", className="mono-sm"),
                            html.Div(f"{d.get('PROVIDER')} ({d.get('SPECIALTY')}) · coder "
                                     f"{d.get('CODER_NAME') or d.get('CODER_ID')}", className="card-sub")])],
                 className="panel-meta"),
        dcc.Link("Full risk breakdown & what-if \u2192", href=f"{base}claim-detail?claim={d['CLAIM_ID']}",
                 className="panel-link"),
        html.Div(d.get("OVERRIDE_REASON"), className="banner banner-warn") if d.get("OVERRIDE_REASON") else None,
    ])

    coding_list = html.Ul([html.Li([html.B(r.get("severity", "")), " ", r.get("reason", "")],
                                   className="sev-" + str(r.get("severity", "")).lower()) for r in reasons]) \
        if reasons else html.P("✓ All coding edits pass.", className="card-sub")

    icd_options = [{"label": f"{o['CODE']} — {o['DESCRIPTION']}", "value": o["CODE"]} for o in (icd_opts or [])]
    fixes = _section(
        "Fix",
        html.Div([
            html.Label("Diagnosis (ICD-10-CM)", htmlFor="fix-icd-dd"),
            html.Div([dcc.Dropdown(id="fix-icd-dd", options=icd_options, value=suggested_icd,
                                   placeholder="Choose a billable code valid for this CPT", className="dd grow"),
                      html.Button("Apply", id="fix-icd-btn", n_clicks=0, className="btn")], className="fix-row"),
        ], className="fix-block", style=None if show_icd else {"display": "none"}),
        html.Div([
            html.Label("Laterality modifier", htmlFor="fix-mod"),
            html.Div([dcc.RadioItems(id="fix-mod", options=["RT", "LT"], value=expected_mod, inline=True,
                                     className="seg seg-sm"),
                      html.Button("Apply", id="fix-mod-btn", n_clicks=0, className="btn")], className="fix-row"),
        ], className="fix-block", style=None if show_mod else {"display": "none"}),
        html.Div([
            html.Label("Prior authorization number (X12 278 / REF*G1)", htmlFor="fix-pa-input"),
            html.Div([dcc.Input(id="fix-pa-input", type="text", maxLength=15, placeholder="e.g. PA4471902233",
                                className="input grow"),
                      html.Button("Attach", id="fix-pa-btn", n_clicks=0, className="btn")], className="fix-row"),
        ], className="fix-block", style=None if show_pa else {"display": "none"}),
        html.Div([
            html.Label("Coverage on date of service"),
            html.Div([html.Span(f"Billed {d.get('PAYER_ID')}, but {d.get('ACTIVE_PAYER')} was active on DOS"),
                      html.Button(f"Re-bill to {d.get('ACTIVE_PAYER')}", id="fix-payer-btn", n_clicks=0,
                                  className="btn")], className="fix-row"),
        ], className="fix-block", style=None if show_payer else {"display": "none"}),
        html.P(("No automated fix: the claim is past the payer's timely filing limit. Attach proof of timely "
                "filing or hold for write-off review.") if late else
               "No automated fix applies. Review the documentation, then approve or hold.",
               className="card-sub", style={"display": "none"} if (any_fix or not pending) else None),
        hidden=not pending,
    )

    decision = _section(
        "Decision",
        dcc.Textarea(id="act-note", placeholder="Reviewer note (required to approve or hold)",
                     className="textarea", maxLength=1000),
        html.Div([
            html.Button("✓ Submit", id="act-submit", n_clicks=0, className="btn btn-primary",
                        disabled=not (pending and route == "AUTO_SUBMIT"),
                        title="Only AUTO_SUBMIT claims can be submitted directly"),
            html.Button("Approve & submit", id="act-approve", n_clicks=0, className="btn",
                        disabled=not (pending and route == "REVIEW" and p["can_approve"]),
                        title="REVIEW claims only; Billing Manager; note required"),
            html.Button("Hold", id="act-hold", n_clicks=0, className="btn", disabled=not pending,
                        title="Keep in queue with a note"),
        ], className="btn-row"),
        hidden=not pending,
    )

    history = _history(hist)

    req_pa, on_file = int(num(d.get("REQ_PA"))) == 1, d.get("PA_NUMBER")
    model_pa = f"model estimate {num(d.get('PA_PROB')):.0%} chance of a CO-197 denial without an auth"
    if req_pa and not on_file:
        pa_text = ("Payer rule: auth required \u00b7 on file: none \u2192 cannot auto-submit "
                   f"(the payer rule overrides the model; {model_pa})")
    elif req_pa:
        pa_text = f"Payer rule: auth required \u00b7 on file: {on_file} \u2713"
    else:
        pa_text = f"Payer rule: no auth required \u00b7 on file: {on_file or 'none'} \u00b7 {model_pa}"
    filing = d.get("FILING_DAYS_LEFT")
    filing_text = ("—" if filing is None else
                   (f"{int(num(filing))} of {int(num(d.get('FILING_LIMIT')))} days left" if num(filing) >= 0 else
                    f"{abs(int(num(filing)))} days past the {int(num(d.get('FILING_LIMIT')))}-day limit"))
    return [
        header,
        _section("Why it's risky", _factors(top),
                 html.P(f"Model {d.get('MODEL_VERSION')} · scored {d.get('SCORED_AT')} in Exasol",
                        className="card-sub")),
        _section(f"Coding check · {coding.get('verdict', '—')}", coding_list),
        _section("Prior auth & filing", html.P(pa_text, className="kv"),
                 html.P(filing_text, className="kv" + (" late" if late else ""))),
        fixes,
        decision,
        _section("Activity", history),
    ]


def _banner(res):
    """Render the 1-row table returned by shield_claim_action / bulk / rescore."""
    if not res or "_error" in res[0]:
        return error_box(res[0]["_error"] if res else "No response")
    r = {k.upper(): v for k, v in res[0].items()}
    if "OUTCOME" not in r:
        return html.Div(r.get("MSG", ""), className="banner banner-ok")
    ok = r["OUTCOME"] == "OK"
    risk = ""
    if ok and r.get("RISK_AFTER") is not None and num(r.get("RISK_AFTER")) != num(r.get("RISK_BEFORE")):
        risk = (f" · risk {num(r['RISK_BEFORE']):.0f} → {num(r['RISK_AFTER']):.0f}"
                f" ({STATUS.get(r.get('ROUTE_BEFORE'), {}).get('label', r.get('ROUTE_BEFORE'))} → "
                f"{STATUS.get(r.get('ROUTE_AFTER'), {}).get('label', r.get('ROUTE_AFTER'))})")
    return html.Div([html.B(("✓ " if ok else "✗ Rejected · ") + str(r["CLAIM_ID"]) + ": "),
                     str(r["MSG"]), risk], className="banner " + ("banner-ok" if ok else "banner-warn"), role="alert")


# ------------------------------------------------------------------------------------------
# Callbacks
# ------------------------------------------------------------------------------------------
def register(app, db):
    has_error = db.has_error

    @app.callback(Output("q-payer", "options"), Input("q-route", "id"))
    def load_payers(_):
        rows = db.rows(Q + "filter_payers.sql")
        return [] if has_error(rows) else [{"label": r["OPT_LABEL"], "value": r["OPT_VALUE"]} for r in rows]

    @app.callback(Output("q-grid", "rowData"), Output("q-summary", "children"), Output("q-bulk", "children"),
                  Output("q-bulk", "disabled"), Output("q-grid", "columnDefs"),
                  Input("q-route", "value"), Input("q-payer", "value"), Input("persona", "value"),
                  Input("coder", "value"), Input("q-version", "data"))
    def load(route, payer, persona, coder, _version):
        scope = dict(payer=payer or "", coder=scope_coder(persona, coder))
        rows = db.rows(Q + "rows.sql", route="" if route == "ALL" else route, **scope)
        s = db.row(Q + "summary.sql", **scope)
        if has_error(rows) or has_error(s):
            err = (rows[0] if has_error(rows) else s)["_error"]
            return [], [error_box(err)], "Submit clean claims", True, no_update
        tiles = []
        for key, action in (("BLOCK", "BLOCK"), ("REVIEW", "REVIEW"), ("AUTO", "AUTO_SUBMIT")):
            st = STATUS[action]
            active = route == action
            tiles.append(html.Div([
                html.Div([html.Span(st["icon"], className="tile-icon", style={"color": st["color"]},
                                    **{"aria-hidden": "true"}), html.Span(st["label"], className="tile-label")]),
                html.Div(f"{int(num(s[key + '_N'])):,}", className="tile-value"),
                html.Div(f"{usd(s[key + '_AMT'])} billed · {st['hint']}", className="tile-detail"),
                html.Div("Showing these · click to clear" if active else "Click to filter", className="tile-cta"),
            ], id={"type": "q-tile", "route": action}, n_clicks=0, role="button", tabIndex="0",
               className="tile tile-click" + (" tile-active" if active else ""),
               title=f"Show only {st['label']} claims" if not active else "Show all claims"))
        tiles.append(dcc.Link([
            html.Div(html.Span("Submitted today", className="tile-label")),
            html.Div(f"{int(num(s['SUBMITTED_TODAY'])):,}", className="tile-value"),
            html.Div(f"{usd(s['SUBMITTED_AMT'])} sent to payers via FirstPass", className="tile-detail"),
            html.Div("Open activity log", className="tile-cta"),
        ], href=db.base + "logs", className="tile tile-neutral tile-click"))
        tiles.append(dcc.Link([
            html.Div(html.Span("Fixes applied today", className="tile-label")),
            html.Div(f"{int(num(s['FIXES_TODAY'])):,}", className="tile-value"),
            html.Div(f"{int(num(s['HOLDS_TODAY'])):,} on hold · every fix re-scored in-database",
                     className="tile-detail"),
            html.Div("Open activity log", className="tile-cta"),
        ], href=db.base + "logs", className="tile tile-neutral tile-click"))
        n_clean = int(num(s["AUTO_N"]))
        label = f"✓ Submit {n_clean:,} clean claims" if n_clean else "No clean claims to submit"
        # coder persona: hide the coder column (it's always them); keep column order stable
        cols = [dict(c, hide=(persona == "coder")) if c.get("field") == "CODER_ID" else c for c in COLUMNS]
        return rows, tiles, label, n_clean == 0, cols

    @app.callback(Output("q-route", "value"), Input({"type": "q-tile", "route": ALL}, "n_clicks"),
                  State("q-route", "value"), prevent_initial_call=True)
    def tile_filter(_clicks, current):
        """Status tiles act as filters: click = show only that route, click the active one again = show all."""
        if not (ctx.triggered and ctx.triggered[0].get("value")) or not isinstance(ctx.triggered_id, dict):
            return no_update
        picked = ctx.triggered_id["route"]
        return "ALL" if current == picked else picked

    @app.callback(Output("q-grid", "dashGridOptions"), Input("q-search", "value"), prevent_initial_call=True)
    def search(text):
        p = Patch()
        p["quickFilterText"] = text or ""
        return p

    @app.callback(Output("q-selected", "data"), Input("q-grid", "selectedRows"), prevent_initial_call=True)
    def select(rows):
        return rows[0]["CLAIM_ID"] if rows else no_update

    @app.callback(Output("q-panel", "children"), Input("q-selected", "data"), Input("q-version", "data"),
                  State("persona", "value"))
    def panel(claim_id, _version, persona):
        if not claim_id:
            return _empty_panel()
        d = db.row(Q + "detail.sql", claim_id=claim_id)
        if has_error(d):
            return error_box(d["_error"])
        if not d:
            return _empty_panel()
        icd_opts = db.rows(Q + "icd_options.sql", cpt=d["CPT"])
        hist = db.rows(Q + "history.sql", claim_id=claim_id)
        return _render_panel(d, [] if has_error(icd_opts) else icd_opts, hist, persona, db.base)

    # ---- single-claim actions ----
    buttons = {"fix-icd-btn": "FIX_ICD", "fix-mod-btn": "FIX_MODIFIER", "fix-pa-btn": "FIX_PA",
               "fix-payer-btn": "FIX_PAYER", "act-submit": "SUBMIT", "act-approve": "APPROVE_SUBMIT",
               "act-hold": "HOLD"}

    @app.callback(Output("q-msg", "children", allow_duplicate=True), Output("q-version", "data", allow_duplicate=True),
                  *[Input(b, "n_clicks") for b in buttons],
                  State("q-selected", "data"), State("fix-icd-dd", "value"), State("fix-mod", "value"),
                  State("fix-pa-input", "value"), State("act-note", "value"), State("persona", "value"),
                  State("coder", "value"), State("q-version", "data"), prevent_initial_call=True)
    def act(*args):
        trig = ctx.triggered_id
        if trig not in buttons or not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update, no_update   # panel re-render, not a click
        claim_id, icd, mod, pa, note, persona, coder, version = args[len(buttons):]
        action = buttons[trig]
        if action == "APPROVE_SUBMIT" and not PERSONAS.get(persona, {}).get("can_approve"):
            return html.Div("Only the Billing Manager can approve REVIEW claims.", className="banner banner-warn"), \
                no_update
        arg = {"FIX_ICD": icd, "FIX_MODIFIER": mod, "FIX_PA": pa}.get(action) or ""
        res = db.run("actions/claim_action.sql", claim_id=claim_id, action=action, arg=arg,
                     actor=actor(persona, coder), note=note or "")
        return _banner(res), (version or 0) + 1

    # ---- bulk submit with inline confirmation (no browser confirm dialog) ----
    @app.callback(Output("q-bulk-confirm", "style"), Output("q-bulk-text", "children"),
                  Input("q-bulk", "n_clicks"), State("q-bulk", "children"), State("q-payer", "value"),
                  prevent_initial_call=True)
    def bulk_ask(n, label, payer):
        if not n:
            return no_update, no_update
        scope = f" for {payer}" if payer else ""
        return {"display": "flex"}, f"{label.replace(chr(0x2713), '').strip()}{scope}? Each is logged to claim_actions."

    @app.callback(Output("q-bulk-confirm", "style", allow_duplicate=True), Input("q-bulk-no", "n_clicks"),
                  prevent_initial_call=True)
    def bulk_cancel(n):
        return {"display": "none"} if n else no_update

    @app.callback(Output("q-msg", "children", allow_duplicate=True), Output("q-version", "data", allow_duplicate=True),
                  Output("q-bulk-confirm", "style", allow_duplicate=True),
                  Input("q-bulk-yes", "n_clicks"), State("q-payer", "value"), State("persona", "value"),
                  State("coder", "value"), State("q-version", "data"), prevent_initial_call=True)
    def bulk_run(n, payer, persona, coder, version):
        if not n:
            return no_update, no_update, no_update
        res = db.run("actions/bulk_submit.sql", actor=actor(persona, coder), payer=payer or "",
                     coder=scope_coder(persona, coder))
        if has_error(res):
            return error_box(res[0]["_error"]), no_update, {"display": "none"}
        r = {k.upper(): v for k, v in res[0].items()}
        msg = html.Div([html.B(f"✓ Submitted {int(num(r['SUBMITTED_CLAIMS'])):,} clean claims"),
                        f" · {usd(r['BILLED_AMOUNT'])} billed · logged to claim_actions"],
                       className="banner banner-ok", role="alert")
        return msg, (version or 0) + 1, {"display": "none"}

    # ---- re-score the whole queue in-database ----
    @app.callback(Output("q-msg", "children", allow_duplicate=True), Output("q-version", "data", allow_duplicate=True),
                  Input("q-rescore", "n_clicks"), State("q-version", "data"), prevent_initial_call=True)
    def rescore(n, version):
        if not n:
            return no_update, no_update
        res = db.run("actions/rescore.sql")
        if has_error(res):
            return error_box(res[0]["_error"]), no_update
        parts = [f"{STATUS.get(r.get('RECOMMENDED_ACTION'), {}).get('label', r.get('RECOMMENDED_ACTION'))}: "
                 f"{int(num(r.get('CLAIMS'))):,}" for r in res]
        msg = html.Div([html.B("↻ Re-scored the queue in Exasol"), " · " + " · ".join(parts) +
                        f" · model {res[0].get('MODEL_VERSION')}"], className="banner banner-ok", role="alert")
        return msg, (version or 0) + 1

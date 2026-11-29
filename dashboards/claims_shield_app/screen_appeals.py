"""
Screen 5 - Appeals Management (Billing Manager).

Open denials ranked by expected recovery = P(win) x denied $ x payer recovery ratio, where P(win)
is the payer x CARC appeal history smoothed toward the CARC-wide rate. Appeal letters are drafted
by Claude (claude-opus-5-5) from PHI-free facts; PHI placeholders are filled locally.
"""
import json
import time

import dash_ag_grid as dag
from dash import Input, Output, State, ctx, dcc, html, no_update

import letters
from ui import SERIES_1, actor, error_box, kpi, num, pct, usd

Q = "queries/appeals/"
STATUSES = [("NOT_STARTED", "To appeal"), ("IN_PROGRESS", "In progress"), ("ALL", "All open")]

COLUMNS = [
    {"field": "CLAIM_ID", "headerName": "Claim", "pinned": "left", "width": 132, "cellClass": "mono"},
    {"field": "PAYER", "headerName": "Payer", "width": 170},
    {"headerName": "Denial", "colId": "CARC", "width": 170,
     "valueGetter": {"function": "params.data.CARC + (params.data.RARC ? ' / ' + params.data.RARC : '') + "
                                 "'  ' + params.data.CATEGORY"}},
    {"field": "DENIED_AMT", "headerName": "Denied", "width": 104, "type": "rightAligned",
     "valueFormatter": {"function": "d3.format('$,.0f')(params.value)"}},
    {"field": "P_WIN", "headerName": "Win prob.", "width": 104, "type": "rightAligned",
     "valueFormatter": {"function": "d3.format('.0%')(params.value)"},
     "cellStyle": {"function": "({background: 'linear-gradient(90deg, #cde2fb ' + (params.value*100) + '%, "
                               "transparent ' + (params.value*100) + '%)'})"}},
    {"field": "EXPECTED_RECOVERY", "headerName": "Expected $", "width": 116, "type": "rightAligned", "sort": "desc",
     "valueFormatter": {"function": "d3.format('$,.0f')(params.value)"}, "cellClass": "strong"},
    {"field": "DAYS_LEFT", "headerName": "Days to deadline", "width": 132, "type": "rightAligned",
     "valueFormatter": {"function": "params.value < 0 ? Math.abs(params.value) + ' overdue' : params.value"},
     "cellClassRules": {"late": "x <= 14"}},
    {"field": "APPEAL_STATUS", "headerName": "Status", "width": 120,
     "valueFormatter": {"function": "({NOT_STARTED: 'To appeal', IN_PROGRESS: 'In progress'})[params.value] || "
                                    "params.value"}},
    {"field": "LETTERS", "headerName": "Letter", "width": 90,
     "valueFormatter": {"function": "params.value > 0 ? '✓ v' + params.value : '—'"}},
    {"field": "CPT", "headerName": "CPT", "width": 80, "cellClass": "mono"},
    {"field": "DENIAL_DATE", "headerName": "Denied on", "width": 110},
]


def layout(params=None):
    return html.Div([
        dcc.Store(id="ap-version", data=0),
        dcc.Store(id="ap-selected", data=(params or {}).get("claim")),
        dcc.Download(id="ap-download"),
        html.Div([
            html.Div([html.Label("Status", htmlFor="ap-status"),
                      dcc.RadioItems(id="ap-status", value="NOT_STARTED", inline=True, className="seg",
                                     options=[{"label": l, "value": v} for v, l in STATUSES])], className="filter"),
            html.Div([html.Label("Payer", htmlFor="ap-payer"),
                      dcc.Dropdown(id="ap-payer", options=[], value=None, placeholder="All payers", className="dd")],
                     className="filter filter-payer"),
            html.Div(id="ap-llm-status", className="filter-actions llm-status"),
        ], className="filters"),
        dcc.Loading(html.Div(id="ap-msg", role="status", **{"aria-live": "polite"}), type="dot", color=SERIES_1),
        html.Div(id="ap-kpis", className="kpi-row kpi-row-4"),
        html.Div([
            html.Section(dag.AgGrid(
                id="ap-grid", rowData=[], columnDefs=COLUMNS, getRowId="params.data.CLAIM_ID",
                defaultColDef={"sortable": True, "resizable": True, "filter": True},
                dashGridOptions={"rowSelection": {"mode": "singleRow", "checkboxes": False,
                                                  "enableClickSelection": True},
                                 "rowHeight": 38, "headerHeight": 36,
                                 "overlayNoRowsTemplate": "No open denials in this view"},
                style={"height": "620px", "width": "100%"}), className="card grid-card"),
            html.Aside(id="ap-panel", className="card panel", children=_empty()),
        ], className="queue-split"),
    ])


def _empty():
    return html.Div([html.H2("Select a denial"),
                     html.P("Ranked by expected recovery. Pick one to see its odds, draft the appeal letter "
                            "with Claude, and submit.", className="card-sub")], className="panel-empty")


def _letter_view(letter, phi):
    filled = letters.fill_phi(letter["LETTER_TEXT"], phi)
    badge = (f"Claude \u00b7 {letter.get('MODEL')} \u00b7 {int(num(letter.get('INPUT_TOKENS')))} in / "
             f"{int(num(letter.get('OUTPUT_TOKENS')))} out tokens"
             if letter["LETTER_SOURCE"] == "CLAUDE" else "Template draft (no Anthropic API key was available)")
    return [html.Div(badge, className="card-sub"),
            html.Pre(filled, className="letter"),
            html.H3("Enclosures", className="sub-h"),
            html.Ul([html.Li(e) for e in (letter.get("ENCLOSURES") or "").split("\n") if e.strip()]),
            html.P("Patient name, member ID and DOB are filled in locally from Exasol; the stored draft and the "
                   "prompt contain placeholders only.", className="card-sub")]


def _panel(c, letter_rows, phi, selected_version):
    days = int(num(c.get("DAYS_LEFT")))
    status = c["APPEAL_STATUS"]
    p_win, decided, won = num(c.get("P_WIN")), int(num(c.get("HIST_DECIDED"))), int(num(c.get("HIST_WON")))
    facts = letters.prompt_facts(c)
    key_src = letters.api_key_source()
    latest = None
    if letter_rows:
        latest = next((l for l in letter_rows if int(num(l["VERSION"])) == int(num(selected_version or 0))),
                      letter_rows[0])
    if latest:
        letter_block = html.Div([
            html.Div([
                dcc.Dropdown(id="ap-letter-version", clearable=False, value=int(num(latest["VERSION"])),
                             options=[{"label": f"v{int(num(l['VERSION']))} \u00b7 {l['CREATED_AT']} \u00b7 "
                                                f"{'Claude' if l['LETTER_SOURCE'] == 'CLAUDE' else 'Template'}",
                                       "value": int(num(l["VERSION"]))} for l in letter_rows],
                             className="dd grow"),
                html.Button("\u2b07 Download .txt", id="ap-dl-btn", n_clicks=0, className="btn"),
            ], className="fix-row"),
            # only this area re-renders when the version changes (the dropdown itself is never re-created)
            html.Div(id="ap-letter-area", children=_letter_view(latest, phi)),
        ])
    else:
        letter_block = html.Div([html.P("No letter yet.", className="card-sub"),
                                 dcc.Dropdown(id="ap-letter-version", style={"display": "none"}),
                                 html.Button(id="ap-dl-btn", n_clicks=0, style={"display": "none"}),
                                 html.Div(id="ap-letter-area")])

    can_act = status == "NOT_STARTED"
    return [
        html.Div([html.Span(c["CLAIM_ID"], className="mono panel-id"),
                  html.Span(f"{c['CARC']}{' / ' + c['RARC'] if c.get('RARC') else ''} · {c.get('CARC_CATEGORY')}",
                            className="chip chip-neutral")], className="panel-title"),
        html.Div([
            html.Div([html.Div(pct(p_win, 0), className="stat-value"), html.Div("win probability", className="kpi-detail")]),
            html.Div([html.Div(usd(c.get("EXPECTED_RECOVERY")), className="stat-value"),
                      html.Div(f"expected of {usd(c.get('BILLED_AMOUNT'))} denied", className="kpi-detail")]),
            html.Div([html.Div(f"{abs(days)}", className="stat-value" + (" late" if days <= 14 else "")),
                      html.Div("days overdue" if days < 0 else f"days to deadline ({c['DEADLINE']})",
                               className="kpi-detail")]),
        ], className="stats"),
        html.P(f"{c['PAYER']} · CPT {c['CPT']}{'-' + c['MODIFIER'] if c.get('MODIFIER') else ''} · "
               f"ICD-10 {c['ICD']} · DOS {c['DATE_OF_SERVICE']} · denied {c['DENIAL_DATE']} · "
               f"{c['PROVIDER']}", className="card-sub"),
        html.Div([html.H3("Why this probability"),
                  html.P(f"{won} of {decided} decided {c['PAYER']} appeals for {c['CARC']} were won; smoothed toward "
                         f"the {c['CARC']} rate across all payers ({pct(num(c.get('P_CARC')), 0)}). Expected "
                         f"recovery uses this payer's historical recovery ratio "
                         f"({pct(num(c.get('RECOVERY_RATIO')), 0)} of billed).", className="kv")],
                 className="panel-section"),
        html.Div([
            html.H3("Appeal letter"),
            html.Div([
                html.Button("✨ Draft with Claude" if key_src else "Draft template letter", id="ap-draft",
                            n_clicks=0, className="btn btn-primary", disabled=status not in ("NOT_STARTED", "IN_PROGRESS"),
                            title=f"{letters.MODEL}, prompt contains no patient identifiers" if key_src else
                            "No Anthropic API key found; a deterministic template will be used"),
            ], className="btn-row"),
            html.Details([html.Summary("Data sent to Claude (no PHI)"),
                          html.Pre(json.dumps(facts, indent=2, default=str), className="facts-json")],
                         className="details"),
            letter_block,
        ], className="panel-section"),
        html.Div([
            html.H3("Decision"),
            dcc.Textarea(id="ap-note", placeholder="Note (required to write off)", className="textarea",
                         maxLength=1000),
            html.Div([
                html.Button("Submit appeal", id="ap-submit", n_clicks=0, className="btn btn-primary",
                            disabled=not (can_act and letter_rows), title="Requires a saved letter"),
                html.Button("Write off", id="ap-writeoff", n_clicks=0, className="btn", disabled=not can_act),
            ], className="btn-row"),
        ], className="panel-section", style=None if can_act else {"display": "none"}),
    ]


def register(app, db):
    has_error = db.has_error

    @app.callback(Output("ap-payer", "options"), Output("ap-llm-status", "children"), Input("ap-status", "id"))
    def init(_):
        rows = db.rows(Q + "filter_payers.sql")
        src = letters.api_key_source()
        status = (html.Span(f"✨ Claude letters on ({letters.MODEL}, key from {src})", className="llm-on")
                  if src else html.Span(["Claude letters off: run ", html.Code("~/dashserverskills/setup-llm-key.sh"),
                                         " to add a key (template drafts until then)"], className="llm-off"))
        return ([] if has_error(rows) else [{"label": r["OPT_LABEL"], "value": r["OPT_VALUE"]} for r in rows]), status

    @app.callback(Output("ap-grid", "rowData"), Output("ap-kpis", "children"),
                  Input("ap-status", "value"), Input("ap-payer", "value"), Input("ap-version", "data"))
    def load(status, payer, _v):
        rows = db.rows(Q + "worklist.sql", status="" if status == "ALL" else status, payer=payer or "")
        s = db.row(Q + "summary.sql", payer=payer or "")
        if has_error(rows) or has_error(s):
            return [], [error_box((rows[0] if has_error(rows) else s)["_error"])]
        win = num(s["WON_12M"]) / num(s["DECIDED_12M"]) if num(s["DECIDED_12M"]) else None
        cards = [
            kpi("To appeal", f"{int(num(s['TO_APPEAL'])):,}", f"{usd(s['TO_APPEAL_AMT'])} denied, not yet appealed"),
            kpi("Expected recovery", usd(s["EXPECTED_RECOVERY"]), "P(win) × denied × payer recovery ratio"),
            kpi("Deadline ≤ 14 days", f"{int(num(s['DUE_14D'])):,}",
                f"{int(num(s['OVERDUE'])):,} already past deadline"),
            kpi("Win rate, 12 months", pct(win, 0),
                f"{int(num(s['WON_12M'])):,} of {int(num(s['DECIDED_12M'])):,} decided · "
                f"{usd(s['RECOVERED_12M'])} recovered · {int(num(s['IN_PROGRESS'])):,} in progress"),
        ]
        return rows, cards

    @app.callback(Output("ap-selected", "data"), Input("ap-grid", "selectedRows"), prevent_initial_call=True)
    def select(rows):
        return rows[0]["CLAIM_ID"] if rows else no_update

    def _render(claim_id, version=None):
        c = db.row(Q + "context.sql", claim_id=claim_id)
        if has_error(c):
            return error_box(c["_error"])
        if not c:
            return html.P(f"{claim_id} has no open denial.", className="card-sub")
        lrows = db.rows(Q + "letters.sql", claim_id=claim_id)
        phi = db.row(Q + "phi.sql", claim_id=claim_id)
        return _panel(c, [] if has_error(lrows) else lrows, {} if has_error(phi) else phi, version)

    @app.callback(Output("ap-panel", "children"), Input("ap-selected", "data"), Input("ap-version", "data"))
    def panel(claim_id, _v):
        return _render(claim_id) if claim_id else _empty()

    @app.callback(Output("ap-letter-area", "children"), Input("ap-letter-version", "value"),
                  State("ap-selected", "data"), prevent_initial_call=True)
    def pick_version(version, claim_id):
        if not claim_id or version is None:
            return no_update
        lrows = db.rows(Q + "letters.sql", claim_id=claim_id)
        phi = db.row(Q + "phi.sql", claim_id=claim_id)
        if has_error(lrows) or not lrows:
            return no_update
        l = next((x for x in lrows if int(num(x["VERSION"])) == int(num(version))), lrows[0])
        return _letter_view(l, {} if has_error(phi) else phi)

    @app.callback(Output("ap-msg", "children", allow_duplicate=True), Output("ap-version", "data", allow_duplicate=True),
                  Input("ap-draft", "n_clicks"), State("ap-selected", "data"), State("persona", "value"),
                  State("coder", "value"), State("ap-version", "data"), prevent_initial_call=True)
    def draft(n, claim_id, persona, coder, version):
        if not n or not claim_id:
            return no_update, no_update
        c = db.row(Q + "context.sql", claim_id=claim_id)
        if has_error(c) or not c:
            return error_box(c["_error"] if has_error(c) else "Denial not found"), no_update
        note = ""
        t0 = time.perf_counter()
        if letters.api_key_source():
            try:
                out = letters.draft_with_claude(letters.prompt_facts(c))
            except letters.LetterError as e:
                out, note = letters.draft_template(c), f" Claude unavailable ({e}); saved a template draft instead."
        else:
            out = letters.draft_template(c)
        draft_ms = (time.perf_counter() - t0) * 1000
        db.log("letter_drafted", "WARN" if note else "INFO", claim_id=claim_id, actor=actor(persona, coder),
               duration_ms=draft_ms, tokens_in=out["input_tokens"] or None, tokens_out=out["output_tokens"] or None,
               cost_usd=letters.estimate_cost(out["model"], out["input_tokens"], out["output_tokens"])
               if out["source"] == "CLAUDE" else None,
               details={"source": out["source"], "model": out["model"], "request_id": out["request_id"],
                        "fallback_reason": note.strip() or None})
        res = db.run("actions/save_letter.sql", claim_id=claim_id, source=out["source"], model=out["model"] or "",
                     text=out["letter"], enclosures="\n".join(out["enclosures"]),
                     input_tokens=int(out["input_tokens"] or 0), output_tokens=int(out["output_tokens"] or 0),
                     request_id=out["request_id"] or "", actor=actor(persona, coder))
        if has_error(res):
            return error_box(res[0]["_error"]), no_update
        r = {k.upper(): v for k, v in res[0].items()}
        ok = r["OUTCOME"] == "OK"
        who = f"Claude ({out['model']})" if out["source"] == "CLAUDE" else "template"
        msg = html.Div([html.B(("✓ " if ok else "✗ ") + f"{claim_id}: "),
                        f"{r['MSG']} · drafted by {who}.{note}"],
                       className="banner " + ("banner-ok" if ok and not note else "banner-warn"), role="alert")
        return msg, (version or 0) + 1

    @app.callback(Output("ap-download", "data"), Input("ap-dl-btn", "n_clicks"), State("ap-selected", "data"),
                  State("ap-letter-version", "value"), prevent_initial_call=True)
    def download(n, claim_id, version):
        if not n or not claim_id:
            return no_update
        lrows = db.rows(Q + "letters.sql", claim_id=claim_id)
        phi = db.row(Q + "phi.sql", claim_id=claim_id)
        if has_error(lrows) or not lrows:
            return no_update
        l = next((x for x in lrows if int(num(x["VERSION"])) == int(num(version or 0))), lrows[0])
        body = letters.fill_phi(l["LETTER_TEXT"], {} if has_error(phi) else phi)
        if l.get("ENCLOSURES"):
            body += "\n\nENCLOSURES:\n" + "\n".join(f"- {e}" for e in l["ENCLOSURES"].split("\n") if e.strip())
        return dict(content=body, filename=f"appeal_{claim_id}_v{int(num(l['VERSION']))}.txt")

    @app.callback(Output("ap-msg", "children", allow_duplicate=True), Output("ap-version", "data", allow_duplicate=True),
                  Input("ap-submit", "n_clicks"), Input("ap-writeoff", "n_clicks"), State("ap-selected", "data"),
                  State("ap-note", "value"), State("persona", "value"), State("coder", "value"),
                  State("ap-version", "data"), prevent_initial_call=True)
    def act(n_submit, n_writeoff, claim_id, note, persona, coder, version):
        trig = ctx.triggered_id
        if trig not in ("ap-submit", "ap-writeoff") or not ctx.triggered[0].get("value") or not claim_id:
            return no_update, no_update
        action = "SUBMIT_APPEAL" if trig == "ap-submit" else "WRITE_OFF"
        res = db.run("actions/appeal_action.sql", claim_id=claim_id, action=action, actor=actor(persona, coder),
                     note=note or "")
        if has_error(res):
            return error_box(res[0]["_error"]), no_update
        r = {k.upper(): v for k, v in res[0].items()}
        ok = r["OUTCOME"] == "OK"
        return html.Div([html.B(("✓ " if ok else "✗ Rejected · ") + f"{claim_id}: "), r["MSG"]],
                        className="banner " + ("banner-ok" if ok else "banner-warn"), role="alert"), \
            ((version or 0) + 1) if ok else no_update

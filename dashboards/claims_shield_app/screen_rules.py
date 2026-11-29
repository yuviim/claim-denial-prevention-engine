"""
Screen 8 - Rules & Alerts (Billing Manager only).

Tabs
  Routing thresholds   payer x CPT auto-submit / block thresholds, edited in a grid with a live what-if:
                       pending-queue impact + out-of-sample backtest on claims adjudicated since go-live.
                       Routing is a pure function of (risk score, thresholds, guardrail), so the what-if is exact;
                       the simulator is cross-checked against the live queue on every load.
  Guardrails & filing  PA-probability / coding-FAIL guardrails and payer timely-filing limits, with impact preview
  Alerts               alert rules (fixed types, editable threshold / severity / channels), inbox with acknowledge,
                       dispatcher + Slack status
  Change history       append-only audit (RULE_CHANGES)

All writes go through database scripts (actions/*.sql) that validate, require a reason and audit;
after a routing change the pending queue is re-scored in-database.
"""
import dash_ag_grid as dag
from dash import Input, Output, State, dcc, html, no_update

from ui import CRITICAL, GOOD_TEXT, SERIES_1, card, error_box, kpi, num, usd

Q = "queries/rules/"
GO_LIVE = "2026-05-31"
ROUTES = ("AUTO_SUBMIT", "REVIEW", "BLOCK")
CHANNEL_SETS = ["IN_APP", "IN_APP,KAFKA", "IN_APP,SLACK", "IN_APP,KAFKA,SLACK"]
CHANGED = {"cell-changed": "params.data && params.value != params.data[params.colDef.field + '0']"}


def _route(score, guard, auto, block):
    if auto is None or block is None:
        return "REVIEW"
    if score >= block:
        return "BLOCK"
    if score < auto:
        return "REVIEW" if guard else "AUTO_SUBMIT"
    return "REVIEW"


def simulate(buckets, rules, which):
    """rules: {cpt: (auto, block)}; returns pending route mix + backtest metrics for one scenario."""
    pend = {r: [0, 0.0] for r in ROUTES}
    hist = {"n": 0, "denied": 0, "caught": 0, "leak_amt": 0.0, "leak_n": 0, "touched": 0, "false_alarm": 0}
    for b in buckets:
        auto, block = rules.get(b["CPT"], (None, None))
        route = _route(num(b["SCORE"]), int(num(b["GUARD"])), auto, block)
        n, amt = int(num(b["N"])), num(b["AMT"])
        if b["SEG"] == "PENDING":
            pend[route][0] += n
            pend[route][1] += amt
        else:
            denied = int(num(b["IS_DENIED"])) == 1
            hist["n"] += n
            hist["touched"] += n if route != "AUTO_SUBMIT" else 0
            if denied:
                hist["denied"] += n
                if route != "AUTO_SUBMIT":
                    hist["caught"] += n
                else:
                    hist["leak_n"] += n
                    hist["leak_amt"] += amt
            elif route != "AUTO_SUBMIT":
                hist["false_alarm"] += n
    return {"which": which, "pending": pend, "hist": hist}


def _ok(persona):
    return persona == "billing_manager"


def _results_banner(results, rescored=None):
    ok = [r for r in results if r.get("OUTCOME") == "OK"]
    bad = [r for r in results if r.get("OUTCOME") not in ("OK", "NOCHANGE")]
    parts = []
    if ok:
        parts.append(html.Span(f"✓ {len(ok)} change(s) applied and audited."))
    if rescored:
        parts.append(html.Span(rescored))
    for r in bad:
        parts.append(html.Span(f"✗ {r.get('MSG') or r.get('_error', 'error')}"))
    if not parts:
        parts = [html.Span("No changes to apply.")]
    return html.Div(parts, className="banner " + ("banner-warn" if bad or not ok else "banner-ok"), role="alert")


def _reason_row(prefix, label):
    return html.Div([
        dcc.Input(id=f"{prefix}-reason", type="text", className="input reason-input", debounce=False,
                  placeholder="Reason for the change (required, audited) — e.g. 'UHC 2026 policy update'"),
        html.Button(label, id=f"{prefix}-apply", n_clicks=0, className="btn btn-primary", disabled=True),
    ], className="apply-row")


# ------------------------------------------------------------------------------------------------ layout
def layout(params=None):
    params = params or {}
    tab = params.get("tab", "thresholds")
    return html.Div([
        dcc.Store(id="rl-version", data=0),
        dcc.Store(id="rl-init", data=0),          # one-shot initial trigger (never an output)
        dcc.Store(id="rl-sim"),
        dcc.Tabs(id="rl-tabs", value=tab, className="tabs", parent_className="tabs-wrap", children=[
            dcc.Tab(label="Routing thresholds", value="thresholds", className="tab", selected_className="tab-on",
                    children=_thresholds_tab(params)),
            dcc.Tab(label="Guardrails & filing limits", value="guardrails", className="tab",
                    selected_className="tab-on", children=_guardrails_tab()),
            dcc.Tab(label="Alerts", value="alerts", className="tab", selected_className="tab-on",
                    children=_alerts_tab()),
            dcc.Tab(label="Change history", value="history", className="tab", selected_className="tab-on",
                    children=card("Rule change audit trail", "Append-only · every change with actor, old → new "
                                  "value and reason", html.Div(id="rl-history"))),
        ]),
    ])


def _thresholds_tab(params):
    return html.Div([
        html.Div([
            html.Div([html.Label("Payer", htmlFor="rl-payer"),
                      dcc.Dropdown(id="rl-payer", value=params.get("payer", "UHC"), clearable=False, className="dd")],
                     className="filter filter-payer"),
            html.Span(id="rl-payer-info", className="asof"),
        ], className="filters"),
        html.Div([
            card("Routing thresholds by CPT",
                 "risk < Auto-submit → auto-submit · risk ≥ Block → block · in between → "
                 "human review. Double-click a cell to edit.",
                 html.Div([
                     dag.AgGrid(id="rl-grid", rowData=[], style={"height": "380px", "width": "100%"},
                                columnDefs=[
                                    {"field": "CPT", "width": 80, "cellClass": "mono", "pinned": "left"},
                                    {"field": "DESCRIPTION", "headerName": "Procedure", "flex": 1, "minWidth": 180,
                                     "tooltipField": "DESCRIPTION"},
                                    {"field": "AUTO_T", "headerName": "Auto-submit <", "width": 120, "editable": True,
                                     "cellEditor": "agNumberCellEditor",
                                     "cellEditorParams": {"min": 1, "max": 100, "precision": 0},
                                     "type": "rightAligned", "cellClassRules": CHANGED},
                                    {"field": "BLOCK_T", "headerName": "Block ≥", "width": 100, "editable": True,
                                     "cellEditor": "agNumberCellEditor",
                                     "cellEditorParams": {"min": 1, "max": 100, "precision": 0},
                                     "type": "rightAligned", "cellClassRules": CHANGED},
                                    {"field": "REQ_PA", "headerName": "Requires PA", "width": 110, "editable": True,
                                     "cellEditor": "agSelectCellEditor", "cellEditorParams": {"values": ["Y", "N"]},
                                     "cellClassRules": CHANGED},
                                    {"field": "PENDING", "headerName": "Pending", "width": 90, "type": "rightAligned"},
                                ],
                                defaultColDef={"resizable": True, "sortable": True},
                                dashGridOptions={"rowHeight": 36, "singleClickEdit": False, "stopEditingWhenCellsLoseFocus": True,
                                                 "tooltipShowDelay": 300}),
                     html.P("Changing ‘Requires PA’ changes a model input (missing-auth flag): its effect is "
                            "visible after Apply, when the queue is re-scored.", className="card-sub"),
                     _reason_row("rl", "Apply & re-score queue"),
                     dcc.Loading(html.Div(id="rl-result"), type="dot", color=SERIES_1),
                 ])),
            card("What-if impact", "Proposed vs current thresholds for this payer",
                 dcc.Loading(html.Div(id="rl-impact"), type="dot", color=SERIES_1)),
        ], className="grid-2 grid-rules"),
    ])


def _guardrails_tab():
    return html.Div([
        html.Div([
            card("Auto-submit guardrails", "Applied after the model: these claims can never auto-submit, whatever the "
                 "risk score", html.Div([
                     html.Div([
                         html.Label("Prior-auth guardrail: hold for review when P(PA required) ≥", htmlFor="gr-pa"),
                         dcc.Input(id="gr-pa", type="number", min=0.2, max=0.95, step=0.05, className="input input-num"),
                         html.Span("and no auth number is on file", className="card-sub"),
                     ], className="field-row"),
                     html.Div([
                         html.Label("Coding-edit FAIL guardrail (NCCI, ICD-10 validity, laterality)", htmlFor="gr-cf"),
                         dcc.RadioItems(id="gr-cf", options=[{"label": "On", "value": "ON"}, {"label": "Off", "value": "OFF"}],
                                        inline=True, className="seg seg-sm"),
                     ], className="field-row"),
                     dcc.Loading(html.Div(id="gr-impact"), type="dot", color=SERIES_1),
                     _reason_row("gr", "Apply & re-score queue"),
                     html.Div(id="gr-result"),
                 ])),
            card("Timely filing limits", "Days from date of service to the payer's filing deadline (CARC CO-29). "
                 "Feeds the model's filing features.", html.Div([
                     dag.AgGrid(id="fl-grid", rowData=[], style={"height": "330px", "width": "100%"},
                                columnDefs=[
                                    {"field": "PAYER_NAME", "headerName": "Payer", "flex": 1, "minWidth": 170},
                                    {"field": "PAYER_TYPE", "headerName": "Type", "width": 150},
                                    {"field": "FILING_LIMIT_DAYS", "headerName": "Filing limit (days)", "width": 140,
                                     "editable": True, "cellEditor": "agNumberCellEditor",
                                     "cellEditorParams": {"min": 30, "max": 730, "precision": 0},
                                     "type": "rightAligned", "cellClassRules": CHANGED},
                                    {"field": "PENDING", "headerName": "Pending", "width": 90, "type": "rightAligned"},
                                ],
                                defaultColDef={"resizable": True, "sortable": True},
                                dashGridOptions={"rowHeight": 34, "stopEditingWhenCellsLoseFocus": True}),
                     html.Div(id="fl-impact"),
                     _reason_row("fl", "Apply & re-score queue"),
                     dcc.Loading(html.Div(id="fl-result"), type="dot", color=SERIES_1),
                 ])),
        ], className="grid-2"),
    ])


def _alerts_tab():
    return html.Div([
        dcc.Loading(html.Div(id="al-kpis", className="kpi-row kpi-row-4"), type="dot", color=SERIES_1),
        card("Alert rules", "Evaluated in Exasol every 30 s by the alert dispatcher · deduplicated per claim / "
             "hour / payer-day · IN_APP is always on",
             html.Div([
                 dag.AgGrid(id="al-rules", rowData=[], style={"height": "215px", "width": "100%"},
                            columnDefs=[
                                {"field": "NAME", "headerName": "Rule", "width": 230, "tooltipField": "DESCRIPTION"},
                                {"field": "THRESHOLD", "headerName": "Threshold", "width": 110, "editable": True,
                                 "cellEditor": "agNumberCellEditor", "type": "rightAligned", "cellClassRules": CHANGED},
                                {"field": "UNIT", "headerName": "", "width": 60},
                                {"field": "SEVERITY", "width": 110, "editable": True, "cellEditor": "agSelectCellEditor",
                                 "cellEditorParams": {"values": ["CRITICAL", "WARNING", "INFO"]}, "cellClassRules": CHANGED},
                                {"field": "CHANNELS", "width": 180, "editable": True, "cellEditor": "agSelectCellEditor",
                                 "cellEditorParams": {"values": CHANNEL_SETS}, "cellClassRules": CHANGED},
                                {"field": "ENABLED", "headerName": "On", "width": 70, "editable": True,
                                 "cellEditor": "agSelectCellEditor", "cellEditorParams": {"values": ["Y", "N"]},
                                 "cellClassRules": CHANGED},
                                {"field": "OPEN_EVENTS", "headerName": "Open", "width": 80, "type": "rightAligned"},
                                {"field": "FIRED_24H", "headerName": "24h", "width": 75, "type": "rightAligned"},
                                {"field": "LAST_EVALUATED", "headerName": "Evaluated", "width": 100, "cellClass": "mono"},
                                {"field": "DESCRIPTION", "headerName": "Condition", "flex": 1, "minWidth": 260,
                                 "tooltipField": "DESCRIPTION"},
                            ],
                            defaultColDef={"resizable": True},
                            dashGridOptions={"rowHeight": 36, "stopEditingWhenCellsLoseFocus": True,
                                             "tooltipShowDelay": 300}),
                 html.Div([
                     dcc.Input(id="al-reason", type="text", className="input reason-input",
                               placeholder="Reason for the change (required, audited)"),
                     html.Button("Save rules", id="al-apply", n_clicks=0, className="btn btn-primary", disabled=True),
                     html.Button("↻ Evaluate now", id="al-eval", n_clicks=0, className="btn"),
                 ], className="apply-row"),
                 dcc.Loading(html.Div(id="al-result"), type="dot", color=SERIES_1),
             ])),
        card("Alert inbox", "Newest first · select alerts and acknowledge", html.Div([
            html.Div([
                dcc.RadioItems(id="al-status", value="OPEN", inline=True, className="seg seg-sm",
                               options=[{"label": "Open", "value": "OPEN"}, {"label": "All", "value": "ALL"}]),
                html.Button("✓ Acknowledge selected", id="al-ack", n_clicks=0, className="btn"),
                html.Span(id="al-ack-result"),
            ], className="apply-row"),
            dag.AgGrid(id="al-inbox", rowData=[], style={"height": "380px", "width": "100%"},
                       columnDefs=[
                           {"field": "FIRED_AT", "headerName": "Fired", "width": 160, "cellClass": "mono"},
                           {"field": "SEVERITY", "width": 105,
                            "cellClassRules": {"coding-fail": "x == 'CRITICAL'", "coding-warn": "x == 'WARNING'"}},
                           {"field": "TITLE", "headerName": "Alert", "flex": 1, "minWidth": 320, "tooltipField": "TITLE"},
                           {"field": "CLAIM_ID", "headerName": "Claim", "width": 130, "cellClass": "mono",
                            "cellRenderer": "markdown"},
                           {"field": "PAYER_ID", "headerName": "Payer", "width": 100},
                           {"field": "AMOUNT", "width": 100, "type": "rightAligned",
                            "valueFormatter": {"function": "params.value == null ? '' : d3.format('$,.0f')(params.value)"}},
                           {"field": "DELIVERED", "headerName": "Delivered", "width": 120},
                           {"field": "ALERT_STATUS", "headerName": "Status", "width": 95},
                           {"field": "ACKED_BY", "headerName": "Acked by", "width": 130},
                       ],
                       defaultColDef={"resizable": True, "sortable": True, "filter": True},
                       dashGridOptions={"rowHeight": 34, "tooltipShowDelay": 300,
                                        "rowSelection": {"mode": "multiRow", "checkboxes": True, "headerCheckbox": True,
                                                         "enableClickSelection": False}}),
        ])),
    ])


# ------------------------------------------------------------------------------------------------ callbacks
def register(app, db):
    has_error = db.has_error

    # ---------------- routing thresholds ----------------
    @app.callback(Output("rl-payer", "options"), Output("rl-payer", "value"),
                  Input("rl-version", "data"), Input("rl-init", "data"), State("rl-payer", "value"))
    def payers(_v, _i, current):
        rows = db.rows(Q + "payers.sql")
        if has_error(rows):
            return [], no_update
        opts = [{"label": f"{r['PAYER_NAME']} ({r['PAYER_ID']})", "value": r["PAYER_ID"]} for r in rows]
        ids = [o["value"] for o in opts]
        return opts, current if current in ids else ("UHC" if "UHC" in ids else ids[0])

    @app.callback(Output("rl-grid", "rowData"), Output("rl-sim", "data"), Output("rl-payer-info", "children"),
                  Input("rl-payer", "value"), Input("rl-version", "data"))
    def load_rules(payer, _v):
        if not payer:
            return no_update, no_update, no_update
        rules = db.rows(Q + "payer_rules.sql", payer=payer)
        if has_error(rules):
            return [], None, error_box(rules[0]["_error"])
        for r in rules:   # originals kept on the row: changed cells are highlighted and diffed on Apply
            r["AUTO_T"], r["BLOCK_T"] = int(num(r["AUTO_T"])), int(num(r["BLOCK_T"]))
            r["AUTO_T0"], r["BLOCK_T0"], r["REQ_PA0"] = r["AUTO_T"], r["BLOCK_T"], r["REQ_PA"]
        buckets = db.rows(Q + "sim_buckets.sql", payer=payer, go_live=GO_LIVE)
        live = db.rows(Q + "queue_routes.sql", payer=payer)
        sim = None if has_error(buckets) or has_error(live) else {"buckets": buckets, "live": live}
        n_pending = sum(int(num(r["PENDING"])) for r in rules)
        return rules, sim, f"{len(rules)} CPT rules · {n_pending:,} pending claims"

    @app.callback(Output("rl-impact", "children"), Output("rl-apply", "disabled"),
                  Input("rl-grid", "cellValueChanged"), Input("rl-sim", "data"), Input("rl-reason", "value"),
                  State("rl-grid", "rowData"))
    def impact(_edit, sim, reason, rows):
        if not rows or not sim:
            return html.P("Loading…", className="card-sub"), True
        errors, changed = [], 0
        for r in rows:
            a, b = r.get("AUTO_T"), r.get("BLOCK_T")
            if a is None or b is None or not (1 <= num(a) <= num(b) <= 100) or num(b) - num(a) < 5:
                errors.append(f"CPT {r['CPT']}: need 1 ≤ auto ≤ block ≤ 100 with a review band ≥ 5")
            if (a, b, r.get("REQ_PA")) != (r["AUTO_T0"], r["BLOCK_T0"], r["REQ_PA0"]):
                changed += 1
        cur = simulate(sim["buckets"], {r["CPT"]: (num(r["AUTO_T0"]), num(r["BLOCK_T0"])) for r in rows}, "current")
        new = simulate(sim["buckets"], {r["CPT"]: (num(r["AUTO_T"]), num(r["BLOCK_T"])) for r in rows}, "proposed")

        # cross-check: the simulator must reproduce the live queue exactly with the current thresholds
        live = {k: 0 for k in ROUTES}
        for x in sim["live"]:
            live[x["ROUTE"]] = live.get(x["ROUTE"], 0) + int(num(x["N"]))
        matches = all(live[k] == cur["pending"][k][0] for k in ROUTES)
        n_live = sum(live.values())

        def row(label, c, n, fmt=lambda v: f"{v:,.0f}", good_down=True):
            d = n - c
            col = None if abs(d) < 1e-9 else (GOOD_TEXT if (d < 0) == good_down else CRITICAL)
            return html.Tr([html.Td(label), html.Td(fmt(c), className="num"), html.Td(fmt(n), className="num"),
                            html.Td(("+" if d > 0 else "") + fmt(d) if abs(d) > 1e-9 else "—", className="num",
                                    style={"color": col, "fontWeight": 600 if col else 400})])

        pc, pn = cur["pending"], new["pending"]
        hc, hn = cur["hist"], new["hist"]

        def rate(h, k, d):
            return 100 * h[k] / h[d] if h[d] else 0

        pct = lambda v: f"{v:.1f}%"   # noqa: E731
        table = html.Table([
            html.Thead(html.Tr([html.Th(""), html.Th("Current", className="num"), html.Th("Proposed", className="num"),
                                html.Th("Δ", className="num")])),
            html.Tbody([
                html.Tr(html.Td(html.B("Pending queue (now)"), colSpan=4), className="group-row"),
                row("✓ Auto-submit", pc["AUTO_SUBMIT"][0], pn["AUTO_SUBMIT"][0], good_down=False),
                row("⚠ Human review", pc["REVIEW"][0], pn["REVIEW"][0]),
                row("⛔ Block", pc["BLOCK"][0], pn["BLOCK"][0]),
                html.Tr(html.Td(html.B(f"Backtest · {hc['n']:,} claims adjudicated since go-live"), colSpan=4),
                        className="group-row"),
                row("Denials caught before submission", rate(hc, "caught", "denied"), rate(hn, "caught", "denied"),
                    pct, good_down=False),
                row("Denied $ that would auto-submit", hc["leak_amt"], hn["leak_amt"], usd),
                row("Human touch rate (review + block)", rate(hc, "touched", "n"), rate(hn, "touched", "n"), pct),
                row("Paid claims sent to humans", hc["false_alarm"], hn["false_alarm"]),
            ]),
        ], className="worklist compact impact-table")
        check = html.Div(("✓ Simulator reproduces the live queue exactly "
                          f"({n_live:,}/{n_live:,} pending claims)") if matches else
                         f"⚠ Simulator differs from the live queue ({ {k: live[k] for k in ROUTES} } live vs "
                         f"{ {k: pc[k][0] for k in ROUTES} } simulated): re-score the queue first",
                         className="card-sub", style={"color": GOOD_TEXT if matches else CRITICAL})
        notes = [html.Div(e, className="banner banner-warn") for e in errors[:3]]
        summary = html.P(f"{changed} rule(s) changed" if changed else "Edit thresholds to see the impact.",
                         className="card-sub")
        disabled = bool(errors) or changed == 0 or len((reason or "").strip()) < 5
        return [summary, table, check, *notes], disabled

    @app.callback(Output("rl-result", "children"), Output("rl-version", "data", allow_duplicate=True),
                  Input("rl-apply", "n_clicks"), State("rl-grid", "rowData"), State("rl-payer", "value"),
                  State("rl-reason", "value"), State("persona", "value"), State("rl-version", "data"),
                  prevent_initial_call=True)
    def apply_rules(_n, rows, payer, reason, persona, version):
        if not _ok(persona):
            return html.Div("Only the Billing Manager can change rules.", className="banner banner-warn"), no_update
        results = []
        for r in rows or []:
            if (r["AUTO_T"], r["BLOCK_T"], r["REQ_PA"]) == (r["AUTO_T0"], r["BLOCK_T0"], r["REQ_PA0"]):
                continue
            res = db.run("actions/set_payer_rule.sql", payer=payer, cpt=r["CPT"], auto=str(int(num(r["AUTO_T"]))),
                         block=str(int(num(r["BLOCK_T"]))), requires_pa=r["REQ_PA"], actor=persona, reason=reason or "")
            results.append(res[0] if res else {"OUTCOME": "ERROR", "MSG": "no result"})
        rescored = None
        if any(r.get("OUTCOME") == "OK" for r in results):
            rs = db.run("actions/rescore.sql")
            rescored = "Pending queue re-scored in-database." if not has_error(rs) else f"Re-score failed: {rs[0]['_error']}"
        return _results_banner(results, rescored), (version or 0) + 1

    # ---------------- guardrails + filing limits ----------------
    @app.callback(Output("gr-pa", "value"), Output("gr-cf", "value"), Output("fl-grid", "rowData"),
                  Input("rl-version", "data"), Input("rl-tabs", "value"))
    def load_guardrails(_v, tab):
        if tab != "guardrails":          # load per tab: keeps parallel DB sessions low (licence limit)
            return no_update, no_update, no_update
        st = db.rows(Q + "settings.sql")
        s = {} if has_error(st) else {r["SETTING_KEY"]: r["SETTING_VALUE"] for r in st}
        payers = db.rows(Q + "payers.sql")
        payers = [] if has_error(payers) else payers
        for p in payers:
            p["FILING_LIMIT_DAYS"] = int(num(p["FILING_LIMIT_DAYS"]))
            p["FILING_LIMIT_DAYS0"] = p["FILING_LIMIT_DAYS"]
        return float(s.get("pa_guardrail_prob", 0.5)), s.get("coding_fail_guardrail", "ON"), payers

    @app.callback(Output("gr-impact", "children"), Output("gr-apply", "disabled"),
                  Input("gr-pa", "value"), Input("gr-cf", "value"), Input("gr-reason", "value"))
    def guardrail_impact(pa, cf, reason):
        if pa is None or cf is None:
            return None, True
        g = db.row(Q + "guardrail_impact.sql", pa_thr=float(pa), cf=cf)
        if has_error(g):
            return error_box(g["_error"]), True
        changed = abs(float(pa) - num(g["CUR_PA"])) > 1e-9 or cf != g["CUR_CF"]
        now, new = int(num(g["HELD_NOW"])), int(num(g["HELD_NEW"]))
        text = [html.B(f"{int(num(g['MODEL_AUTO'])):,}"), " pending claims score below their auto-submit threshold. "
                "Guardrails hold back ", html.B(f"{now:,}"), " of them today"]
        if changed:
            d = new - now
            text += [" → ", html.B(f"{new:,}"), " with this proposal (",
                     html.Span(f"{'+' if d > 0 else ''}{d:,}", style={"color": GOOD_TEXT if d >= 0 else CRITICAL,
                                                                     "fontWeight": 600}), ")."]
            if cf == "OFF":
                text += [html.Br(), html.Span(f"⚠ Turning the coding guardrail off lets {int(num(g['CODING_FAILS'])):,}"
                                              " claims with a failed coding edit auto-submit.", style={"color": CRITICAL})]
        else:
            text.append(".")
        valid = 0.2 <= float(pa) <= 0.95
        return html.P(text, className="impact-text"), not (changed and valid and len((reason or "").strip()) >= 5)

    @app.callback(Output("gr-result", "children"), Output("rl-version", "data", allow_duplicate=True),
                  Input("gr-apply", "n_clicks"), State("gr-pa", "value"), State("gr-cf", "value"),
                  State("gr-reason", "value"), State("persona", "value"), State("rl-version", "data"),
                  prevent_initial_call=True)
    def apply_guardrails(_n, pa, cf, reason, persona, version):
        if not _ok(persona):
            return html.Div("Only the Billing Manager can change guardrails.", className="banner banner-warn"), no_update
        results = []
        for key, val in (("pa_guardrail_prob", f"{float(pa):.2f}"), ("coding_fail_guardrail", cf)):
            res = db.run("actions/set_setting.sql", key=key, value=val, actor=persona, reason=reason or "")
            results.append(res[0] if res else {"OUTCOME": "ERROR"})
        rescored = None
        if any(r.get("OUTCOME") == "OK" for r in results):
            rs = db.run("actions/rescore.sql")
            rescored = "Pending queue re-scored in-database." if not has_error(rs) else f"Re-score failed: {rs[0]['_error']}"
        return _results_banner(results, rescored), (version or 0) + 1

    @app.callback(Output("fl-impact", "children"), Output("fl-apply", "disabled"),
                  Input("fl-grid", "cellValueChanged"), Input("fl-reason", "value"), State("fl-grid", "rowData"))
    def filing_impact(_edit, reason, rows):
        changed = [r for r in rows or [] if r.get("FILING_LIMIT_DAYS") != r.get("FILING_LIMIT_DAYS0")]
        if not changed:
            return html.P("Edit a filing limit to preview which pending claims become late or recover.",
                          className="card-sub"), True
        b = db.rows(Q + "filing_buckets.sql")
        if has_error(b):
            return error_box(b[0]["_error"]), True
        items, bad = [], False
        for r in changed:
            new = num(r["FILING_LIMIT_DAYS"], None)
            if new is None or not 30 <= new <= 730 or new != int(new):
                bad = True
                items.append(html.Li(f"{r['PAYER_NAME']}: limit must be 30–730 whole days"))
                continue
            mine = [x for x in b if x["PAYER_ID"] == r["PAYER_ID"]]
            late_now = sum(int(num(x["N"])) for x in mine if num(x["DAYS"]) > r["FILING_LIMIT_DAYS0"])
            late_new = sum(int(num(x["N"])) for x in mine if num(x["DAYS"]) > new)
            items.append(html.Li([html.B(r["PAYER_NAME"]), f": {r['FILING_LIMIT_DAYS0']} → {int(new)} days · "
                                  f"pending claims past the limit {late_now:,} → {late_new:,}"]))
        ok = not bad and len((reason or "").strip()) >= 5
        return html.Ul(items, className="impact-list"), not ok

    @app.callback(Output("fl-result", "children"), Output("rl-version", "data", allow_duplicate=True),
                  Input("fl-apply", "n_clicks"), State("fl-grid", "rowData"), State("fl-reason", "value"),
                  State("persona", "value"), State("rl-version", "data"), prevent_initial_call=True)
    def apply_filing(_n, rows, reason, persona, version):
        if not _ok(persona):
            return html.Div("Only the Billing Manager can change filing limits.", className="banner banner-warn"), no_update
        results = []
        for r in rows or []:
            if r.get("FILING_LIMIT_DAYS") != r.get("FILING_LIMIT_DAYS0"):
                res = db.run("actions/set_filing_limit.sql", payer=r["PAYER_ID"], days=str(int(num(r["FILING_LIMIT_DAYS"]))),
                             actor=persona, reason=reason or "")
                results.append(res[0] if res else {"OUTCOME": "ERROR"})
        rescored = None
        if any(r.get("OUTCOME") == "OK" for r in results):
            rs = db.run("actions/rescore.sql")
            rescored = "Pending queue re-scored in-database." if not has_error(rs) else f"Re-score failed: {rs[0]['_error']}"
        return _results_banner(results, rescored), (version or 0) + 1

    # ---------------- alerts ----------------
    @app.callback(Output("al-kpis", "children"), Output("al-rules", "rowData"),
                  Input("rl-version", "data"), Input("rl-tabs", "value"))
    def load_alerts(_v, tab):
        if tab != "alerts":
            return no_update, no_update
        k = db.row(Q + "alert_kpis.sql")
        rules = db.rows(Q + "alert_rules.sql")
        rules = [] if has_error(rules) else rules
        for r in rules:
            r["THRESHOLD"] = num(r["THRESHOLD"])
            for f in ("THRESHOLD", "SEVERITY", "CHANNELS", "ENABLED"):
                r[f + "0"] = r[f]
        if has_error(k):
            return [error_box(k["_error"])], rules
        secs = k.get("DISPATCHER_SECS")
        running = secs is not None and num(secs) < 150
        slack = k.get("SLACK_CONFIGURED") == "true"
        cards = [
            kpi("Open critical alerts", f"{int(num(k['OPEN_CRITICAL'])):,}", "e.g. high-dollar claims blocked",
                accent=CRITICAL if num(k["OPEN_CRITICAL"]) else None),
            kpi("Open warnings", f"{int(num(k['OPEN_WARNING'])):,}", f"{int(num(k['FIRED_24H'])):,} alerts fired in 24 h"),
            kpi("Alert dispatcher", "✓ running" if running else "✗ stopped",
                f"last heartbeat {k.get('DISPATCHER_LAST_BEAT') or '—'}",
                accent=GOOD_TEXT if running else CRITICAL),
            kpi("Slack", "✓ connected" if slack else "not configured",
                f"{int(num(k['UNDELIVERED_SLACK'])):,} open alerts waiting for Slack" if not slack else
                "summary message per 30 s cycle",
                "add a webhook in ~/.exasol-starter-kit/credentials/slack_webhook_url" if not slack else None),
        ]
        return cards, rules

    @app.callback(Output("al-apply", "disabled"), Input("al-rules", "cellValueChanged"), Input("al-reason", "value"),
                  State("al-rules", "rowData"))
    def alert_dirty(_edit, reason, rows):
        changed = any(any(r.get(f) != r.get(f + "0") for f in ("THRESHOLD", "SEVERITY", "CHANNELS", "ENABLED"))
                      for r in rows or [])
        return not (changed and len((reason or "").strip()) >= 5)

    @app.callback(Output("al-result", "children"), Output("rl-version", "data", allow_duplicate=True),
                  Input("al-apply", "n_clicks"), Input("al-eval", "n_clicks"), State("al-rules", "rowData"),
                  State("al-reason", "value"), State("persona", "value"), State("rl-version", "data"),
                  prevent_initial_call=True)
    def save_or_eval(_a, _e, rows, reason, persona, version):
        from dash import ctx
        if not _ok(persona):
            return html.Div("Only the Billing Manager can change alert rules.", className="banner banner-warn"), no_update
        if ctx.triggered_id == "al-eval":
            res = db.run("actions/evaluate_alerts.sql")
            if has_error(res):
                return error_box(res[0]["_error"]), no_update
            fired = {r["RULE_ID"]: int(num(r["NEW_EVENTS"])) for r in res}
            msg = ", ".join(f"{k}: {v}" for k, v in fired.items() if v) or "no new alerts"
            return html.Div(f"✓ Evaluated {len(fired)} rule(s) in Exasol — {msg}.", className="banner banner-ok"), \
                (version or 0) + 1
        results = []
        for r in rows or []:
            if any(r.get(f) != r.get(f + "0") for f in ("THRESHOLD", "SEVERITY", "CHANNELS", "ENABLED")):
                res = db.run("actions/set_alert_rule.sql", rule_id=r["RULE_ID"], threshold=str(num(r["THRESHOLD"])),
                             severity=r["SEVERITY"], channels=r["CHANNELS"],
                             enabled="true" if r["ENABLED"] == "Y" else "false", actor=persona, reason=reason or "")
                results.append(res[0] if res else {"OUTCOME": "ERROR"})
        return _results_banner(results), (version or 0) + 1

    @app.callback(Output("al-inbox", "rowData"), Input("al-status", "value"), Input("rl-version", "data"),
                  Input("rl-tabs", "value"))
    def inbox(status, _v, tab):
        if tab != "alerts":
            return no_update
        rows = db.rows(Q + "alert_events.sql", alert_status=status or "OPEN")
        if has_error(rows):
            return []
        for r in rows:
            if r.get("CLAIM_ID"):
                r["CLAIM_ID"] = f"[{r['CLAIM_ID']}]({db.base}claim-detail?claim={r['CLAIM_ID']})"
        return rows

    @app.callback(Output("al-ack-result", "children"), Output("rl-version", "data", allow_duplicate=True),
                  Input("al-ack", "n_clicks"), State("al-inbox", "selectedRows"), State("persona", "value"),
                  State("rl-version", "data"), prevent_initial_call=True)
    def ack(_n, selected, persona, version):
        if not _ok(persona):
            return "Only the Billing Manager can acknowledge alerts.", no_update
        if not selected:
            return "Select alerts first.", no_update
        ids = ",".join(str(int(num(r["EVENT_ID"]))) for r in selected)
        res = db.run("actions/ack_alerts.sql", event_ids=ids, actor=persona)
        if has_error(res):
            return error_box(res[0]["_error"]), no_update
        return f"✓ {res[0]['MSG']}", (version or 0) + 1

    # ---------------- history ----------------
    @app.callback(Output("rl-history", "children"), Input("rl-version", "data"), Input("rl-tabs", "value"))
    def history(_v, tab):
        if tab != "history":
            return no_update
        rows = db.rows(Q + "changes.sql")
        if has_error(rows):
            return error_box(rows[0]["_error"])
        if not rows:
            return html.P("No rule changes yet.", className="card-sub")
        return dag.AgGrid(rowData=rows, style={"height": "520px", "width": "100%"},
                          columnDefs=[{"field": "CHANGED_AT", "headerName": "When", "width": 160, "cellClass": "mono"},
                                      {"field": "ACTOR", "width": 140},
                                      {"field": "OBJECT_TYPE", "headerName": "Type", "width": 120},
                                      {"field": "OBJECT_KEY", "headerName": "Object", "width": 160, "cellClass": "mono"},
                                      {"field": "FIELD_NAME", "headerName": "Field", "width": 170},
                                      {"field": "OLD_VALUE", "headerName": "Old", "width": 110, "cellClass": "mono"},
                                      {"field": "NEW_VALUE", "headerName": "New", "width": 110, "cellClass": "mono"},
                                      {"field": "REASON", "flex": 1, "minWidth": 240, "tooltipField": "REASON"}],
                          defaultColDef={"resizable": True, "sortable": True, "filter": True},
                          dashGridOptions={"rowHeight": 34, "tooltipShowDelay": 300})

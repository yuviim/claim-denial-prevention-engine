"""
Integrations (Billing Manager): federated sources + Kafka streaming, live.

Federation: the hospital EHR (PostgreSQL) is queried live through STARTER_KIT.EHR_FETCH and the EHR.* views;
the findings below join Exasol claims to EHR data at query time (nothing is copied).
Streaming: claims arriving on Kafka `claims.submitted` are scored in-database by the stream processor;
decisions go out on `claims.scored` / `claims.alerts`.
"""
import dash_ag_grid as dag
import plotly.graph_objects as go
from dash import Input, Output, dcc, html

import import_ui
import sources_ui
from ui import INK2, SERIES_1, STATUS, base_fig, card, error_box, kpi, message_fig, num

Q = "queries/integrations/"
ROUTE_FMT = {"function": "({BLOCK: '⛔ Block', REVIEW: '⚠ Review', AUTO_SUBMIT: '✓ Auto-submit'})"
                         "[params.value] || params.value"}
ROUTE_CLASS = {"route-block": "x == 'BLOCK'", "route-review": "x == 'REVIEW'", "route-auto": "x == 'AUTO_SUBMIT'"}


def layout(params=None):
    tab = (params or {}).get("tab", "sources")
    return html.Div(className="tabs-page", children=[
        html.Div([html.Button("\u21bb Refresh", id="in-refresh", n_clicks=0, className="btn"),
                  dcc.Interval(id="in-tick", interval=15000)], className="toolbar"),
        dcc.Tabs(id="in-tabs", value=tab, className="tabs", parent_className="tabs-wrap", children=[
            dcc.Tab(label="Data sources", value="sources", className="tab", selected_className="tab-on",
                    children=sources_ui.layout()),
            dcc.Tab(label="Import data", value="import", className="tab", selected_className="tab-on",
                    children=import_ui.layout()),
            dcc.Tab(label="EHR findings", value="ehr", className="tab", selected_className="tab-on", children=[
                dcc.Loading(html.Div(id="in-fed-kpis", className="kpi-row kpi-row-4"), type="dot", color=SERIES_1),
                card("Hospital EHR (PostgreSQL) \u00b7 federated live",
                     "Exasol claims joined at query time to EHR prior authorizations and verified coverage. "
                     "Data stays in PostgreSQL.",
                     dcc.Loading(html.Div(id="in-fed-findings"), type="dot", color=SERIES_1)),
            ]),
            dcc.Tab(label="FHIR R4", value="fhir", className="tab", selected_className="tab-on", children=[
                dcc.Loading(html.Div(id="in-fhir-kpis", className="kpi-row kpi-row-4"), type="dot", color=SERIES_1),
                html.Div(id="in-fhir-note"),
            ]),
            dcc.Tab(label="Streaming", value="streaming", className="tab", selected_className="tab-on", children=[
                dcc.Loading(html.Div(id="in-stream-kpis", className="kpi-row kpi-row-4"), type="dot", color=SERIES_1),
                html.Div([
                    card("Streamed claims per minute", "Last 2 hours \u00b7 claims.submitted \u2192 scored in Exasol",
                         dcc.Graph(id="in-throughput", config={"displayModeBar": False})),
                    card("Latest streamed claims", "Kafka partition/offset lineage \u00b7 decision made in-database",
                         html.Div(id="in-stream-latest")),
                ], className="grid-2"),
            ]),
        ]),
    ])


def register(app, db):
    sources_ui.register(app, db)
    import_ui.register(app, db)
    has_error = db.has_error
    inputs = [Input("in-refresh", "n_clicks"), Input("in-tick", "n_intervals")]

    @app.callback(Output("in-fed-kpis", "children"), Output("in-fed-findings", "children"), *inputs)
    def federation(_n, _t):
        s = db.row(Q + "ehr_status.sql")
        if has_error(s):
            err = error_box(s["_error"])
            return [err], html.P("EHR unreachable: is ehr-postgres running? (federation/start_ehr_postgres.sh)",
                                 className="card-sub")
        cards = [
            kpi("EHR prior authorizations", f"{int(num(s['AUTHS'])):,}", f"{int(num(s['APPROVED_AUTHS'])):,} approved"),
            kpi("EHR clinical documents", f"{int(num(s['DOCUMENTS'])):,}", f"{int(num(s['UNSIGNED_DOCS'])):,} unsigned"),
            kpi("Approved auth not on claim", f"{int(num(s['AUTH_NOT_ON_CLAIM'])):,}",
                "pending claims fixable now: attach the EHR auth number"),
            kpi("Coverage mismatch vs EHR", f"{int(num(s['COVERAGE_MISMATCH'])):,}",
                "pending claims billed to a payer the EHR doesn't verify on DOS"),
        ]
        f = db.rows(Q + "ehr_findings.sql")
        if has_error(f):
            return cards, error_box(f[0]["_error"])
        if not f:
            return cards, html.P("No federated findings on pending claims.", className="card-sub")
        grid = dag.AgGrid(
            rowData=f, style={"height": "360px", "width": "100%"},
            columnDefs=[
                {"field": "CLAIM_ID", "headerName": "Claim", "width": 130, "cellClass": "mono", "pinned": "left",
                 "cellRenderer": "markdown"},
                {"field": "FINDING", "headerName": "Federated finding", "flex": 1, "minWidth": 240},
                {"field": "EHR_VALUE", "headerName": "EHR value", "width": 150, "cellClass": "mono"},
                {"field": "PAYER", "headerName": "Billed payer", "width": 180},
                {"field": "CPT", "width": 80, "cellClass": "mono"},
                {"field": "RISK_SCORE", "headerName": "Risk", "width": 80, "type": "rightAligned",
                 "valueFormatter": {"function": "d3.format('.0f')(params.value)"}},
                {"field": "REC_ACTION", "headerName": "Route", "width": 125, "valueFormatter": ROUTE_FMT,
                 "cellClassRules": ROUTE_CLASS},
            ],
            defaultColDef={"sortable": True, "resizable": True, "filter": True},
            dashGridOptions={"rowHeight": 36})
        for r in f:   # deep link into the queue, where the fix is one click
            r["CLAIM_ID"] = f"[{r['CLAIM_ID']}]({db.base}queue?claim={r['CLAIM_ID']})"
        return cards, [grid, html.P("Click a claim to open it in the Pre-Submit Queue.", className="card-sub")]

    @app.callback(Output("in-fhir-kpis", "children"), Output("in-fhir-note", "children"), *inputs)
    def fhir(_n, _t):
        f = db.row(Q + "fhir_status.sql")
        if has_error(f):
            return [error_box(f["_error"])], None
        if not f:
            return [kpi("FHIR connector", "no sync yet", "run fhir/start_fhir.sh")], None
        ok = f["RUN_STATUS"] == "OK"
        age = num(f.get("AGE_S"))
        age_txt = f"{age / 60:.0f} min ago" if age >= 60 else f"{age:.0f} s ago"
        n_res = int(num(f["COVERAGE_N"]) + num(f["PREAUTH_N"]) + num(f["DOCUMENTS_N"]))
        # like-for-like: live federation restricted to the synced patients must give the same findings
        agree = (int(num(f["FED_AUTH_SYNCED"])) == int(num(f["AUTH_NOT_ON_CLAIM"])) and
                 int(num(f["FED_COVERAGE_SYNCED"])) == int(num(f["COVERAGE_PROBLEMS"])))
        unsynced = int(num(f["UNSYNCED_PATIENTS"]))
        cards = [
            kpi("Last FHIR sync", ("\u2713 " if ok else "\u2717 ") + f["RUN_STATUS"].lower(),
                f"{age_txt} \u00b7 source {f['FHIR_SOURCE']} \u00b7 {num(f['DURATION_MS']) / 1000:.1f}s, "
                f"{int(num(f['HTTP_CALLS'])):,} API calls",
                accent=STATUS["AUTO_SUBMIT"]["color"] if ok else STATUS["BLOCK"]["color"]),
            kpi("Patients matched by MRN", f"{int(num(f['RESOLVED'])):,} / {int(num(f['PATIENTS'])):,}",
                "pending-claim population, Patient?identifier="),
            kpi("Resources synced", f"{n_res:,}",
                f"{int(num(f['COVERAGE_N'])):,} Coverage \u00b7 {int(num(f['PREAUTH_N'])):,} prior auths "
                f"\u00b7 {int(num(f['DOCUMENTS_N'])):,} documents"),
            kpi("FHIR findings", f"{int(num(f['AUTH_NOT_ON_CLAIM']))} auths \u00b7 {int(num(f['COVERAGE_PROBLEMS']))} coverage",
                ("\u2713 identical to live EHR federation for the synced patients" if agree else
                 "\u26a0 differs from live EHR federation for the same patients"),
                f"{unsynced:,} new pending patients arrive with the next sync" if unsynced else None),
        ]
        note = html.P(["Standards-based connector (SMART Backend Services auth, the method Epic uses for "
                       "server-to-server apps) syncing ", html.Code(f["BASE_URL"]), " into Exasol schema FHIR. "
                       "Minimum necessary: no names, birth dates or member IDs are stored."
                       + (f" Last error: {f['ERROR_TEXT']}" if f.get("ERROR_TEXT") else "")], className="card-sub")
        return cards, note

    @app.callback(Output("in-stream-kpis", "children"), Output("in-throughput", "figure"),
                  Output("in-stream-latest", "children"), *inputs)
    def streaming(_n, _t):
        k = db.row(Q + "stream_kpis.sql")
        if has_error(k):
            return [error_box(k["_error"])], message_fig("No data"), None
        # running = heard from recently (batches or 60s heartbeats) and not stopped/failed since
        secs = k.get("SECS_SINCE_HEARTBEAT")
        running = (secs is not None and num(secs) < 150
                   and k.get("LAST_LIFECYCLE") not in ("processor_stopped", "batch_failed"))
        cards = [
            kpi("Stream processor", ("✓ running" if running else "✗ stopped"),
                f"last heartbeat {k.get('LAST_HEARTBEAT') or '—'}",
                accent=STATUS["AUTO_SUBMIT"]["color"] if running else STATUS["BLOCK"]["color"]),
            kpi("Claims streamed", f"{int(num(k['STREAMED_TOTAL'])):,}",
                f"{int(num(k['STREAMED_1H'])):,} in the last hour · {int(num(k['BATCHES'])):,} micro-batches"),
            kpi("Event → decision latency", f"{num(k.get('P50_E2E_MS')) / 1000:.1f}s" if k.get("P50_E2E_MS") else "—",
                f"median · in-database scoring {num(k.get('P50_SCORING_MS')) / 1000:.1f}s per batch"
                if k.get("P50_SCORING_MS") else None),
            kpi("Dead-letter queue", f"{int(num(k['DLQ'])):,}", "invalid events routed to claims.dlq"),
        ]
        t = db.rows(Q + "stream_throughput.sql")
        if has_error(t) or not t:
            fig = message_fig("No streamed claims in the last 2 hours", 280)
        else:
            fig = base_fig(280)
            fig.add_trace(go.Bar(x=[r["MINUTE_TS"] for r in t], y=[num(r["CLAIMS"]) for r in t], name="claims",
                                 marker=dict(color=SERIES_1, cornerradius=3),
                                 customdata=[int(num(r["BLOCK_COUNT"])) for r in t],
                                 hovertemplate="%{x}<br><b>%{y}</b> claims · %{customdata} blocked<extra></extra>"))
            fig.update_xaxes(type="category", tickfont=dict(color=INK2))
            fig.update_layout(bargap=0.3)
        latest = db.rows(Q + "stream_latest.sql")
        table = error_box(latest[0]["_error"]) if has_error(latest) else dag.AgGrid(
            rowData=latest, style={"height": "280px", "width": "100%"},
            columnDefs=[{"field": "CLAIM_ID", "headerName": "Claim", "width": 130, "cellClass": "mono"},
                        {"field": "INGESTED", "width": 95, "cellClass": "mono"},
                        {"headerName": "Kafka", "valueGetter": {"function": "'p' + params.data.PART + ' @' + "
                                                                            "params.data.KAFKA_OFFSET"},
                         "width": 100, "cellClass": "mono"},
                        {"field": "PAYER_ID", "headerName": "Payer", "width": 100},
                        {"field": "CPT", "width": 75, "cellClass": "mono"},
                        {"field": "RISK_SCORE", "headerName": "Risk", "width": 75, "type": "rightAligned",
                         "valueFormatter": {"function": "params.value == null ? '' : d3.format('.0f')(params.value)"}},
                        {"field": "REC_ACTION", "headerName": "Route", "width": 125, "valueFormatter": ROUTE_FMT,
                         "cellClassRules": ROUTE_CLASS},
                        {"field": "TOP_FACTOR", "headerName": "Top factor", "flex": 1, "minWidth": 160}],
            defaultColDef={"sortable": True, "resizable": True}, dashGridOptions={"rowHeight": 34})
        return cards, fig, table

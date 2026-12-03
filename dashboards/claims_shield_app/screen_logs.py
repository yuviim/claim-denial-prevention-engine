"""
Activity & Logs (Billing Manager): STARTER_KIT.SHIELD_LOG (structured service logs from the Dash app, stream
processor, simulator, LLM and Ask Shield calls) merged with human claim actions (CLAIM_ACTIONS).
No PHI is logged: claim IDs, codes, timings, tokens and outcomes only.
"""
import dash_ag_grid as dag
import plotly.graph_objects as go
from dash import Input, Output, dcc, html

from ui import INK2, base_fig, card, error_box, kpi, message_fig, num, usd, LOADER

Q = "queries/logs/"
WINDOWS = [(1, "1 hour"), (24, "24 hours"), (168, "7 days")]
# fixed hue per service (colour follows the entity, never its rank); validated slots 1-3 + neutral
SERVICE_COLORS = {"dash-app": "#27272a", "stream-processor": "#eb6834", "claim-simulator": "#1baf7a",
                  "integration-service": "#eda100", "fhir-sync": "#e87ba4", "alert-dispatcher": "#6250d6"}
# validated categorical slots 1-5 + 7 in fixed order (green/red skipped: they read as status); legend + table view
# provide the relief the contrast check asks for


def layout(params=None):
    return html.Div([
        html.Div([
            html.Div([html.Label("Window", htmlFor="lg-hours"),
                      dcc.RadioItems(id="lg-hours", value=24, inline=True, className="seg",
                                     options=[{"label": l, "value": h} for h, l in WINDOWS])], className="filter"),
            html.Div([html.Label("Service", htmlFor="lg-service"),
                      dcc.Dropdown(id="lg-service", value=None, placeholder="All services", className="dd",
                                   options=["dash-app", "stream-processor", "claim-simulator", "alert-dispatcher", "fhir-sync",
                                            "integration-service", "claim-action"])],
                     className="filter filter-payer"),
            html.Div([html.Label("Level", htmlFor="lg-level"),
                      dcc.Dropdown(id="lg-level", value=None, placeholder="All levels", className="dd",
                                   options=["ERROR", "WARN", "INFO"])], className="filter"),
            html.Div([html.Label("Search", htmlFor="lg-search"),
                      dcc.Input(id="lg-search", type="search", placeholder="claim, event, actor…",
                                className="input")], className="filter"),
            html.Button("↻ Refresh", id="lg-refresh", n_clicks=0, className="btn"),
        ], className="filters"),
        dcc.Loading(html.Div(id="lg-kpis", className="kpi-row kpi-row-4"), **LOADER),
        card("Events over time", "By service · errors marked", dcc.Graph(id="lg-timeline",
                                                                              config={"displayModeBar": False})),
        card("Activity feed", "Service logs + human claim actions, newest first",
             dag.AgGrid(id="lg-grid", rowData=[], style={"height": "520px", "width": "100%"},
                        columnDefs=[
                            {"field": "TS", "headerName": "Time", "width": 160, "cellClass": "mono", "sort": "desc"},
                            {"field": "SERVICE", "headerName": "Service", "width": 140},
                            {"field": "LOG_LEVEL", "headerName": "Level", "width": 85,
                             "cellClassRules": {"coding-fail": "params.value == 'ERROR'", "coding-warn": "params.value == 'WARN'"}},
                            {"field": "EVENT", "headerName": "Event", "width": 190},
                            {"field": "CLAIM_ID", "headerName": "Claim", "width": 130, "cellClass": "mono"},
                            {"field": "ACTOR", "headerName": "Actor", "width": 150},
                            {"field": "DURATION_MS", "headerName": "ms", "width": 85, "type": "rightAligned",
                             "valueFormatter": {"function": "params.value == null ? '' : d3.format(',.0f')(params.value)"}},
                            {"field": "COST_USD", "headerName": "Cost", "width": 85, "type": "rightAligned",
                             "valueFormatter": {"function": "params.value == null ? '' : d3.format('$.4f')(params.value)"}},
                            {"field": "DETAILS", "headerName": "Details", "flex": 1, "minWidth": 300,
                             "tooltipField": "DETAILS"},
                        ],
                        defaultColDef={"sortable": True, "resizable": True, "filter": True},
                        dashGridOptions={"rowHeight": 34, "tooltipShowDelay": 300})),
    ])


def register(app, db):
    has_error = db.has_error

    @app.callback(Output("lg-kpis", "children"), Output("lg-timeline", "figure"), Output("lg-grid", "rowData"),
                  Input("lg-hours", "value"), Input("lg-service", "value"), Input("lg-level", "value"),
                  Input("lg-refresh", "n_clicks"))
    def load(hours, service, level, _n):
        hours = int(hours)
        k = db.row(Q + "kpis.sql", hours=hours)
        if has_error(k):
            return [error_box(k["_error"])], message_fig("No data"), []
        cards = [
            kpi("Events", f"{int(num(k['EVENTS'])):,}", f"{int(num(k['HUMAN_ACTIONS'])):,} human claim actions"),
            kpi("Errors / warnings", f"{int(num(k['ERR_COUNT'])):,} / {int(num(k['WARN_COUNT'])):,}",
                "ERROR = failed query or batch · WARN = rejected action, blocked query, DLQ"),
            kpi("LLM calls", f"{int(num(k['LLM_CALLS'])):,}", f"{usd(k['LLM_COST'])} estimated cost"
                if num(k["LLM_COST"]) >= 1 else f"${num(k['LLM_COST']):.4f} estimated cost"),
            kpi("Action latency (median)", f"{num(k['P50_ACTION_MS']):,.0f} ms" if k.get("P50_ACTION_MS") else "—",
                "queue + appeal actions incl. in-database re-scoring"),
        ]
        grain = "MI" if hours <= 1 else ("HH" if hours <= 24 else "DD")
        t = db.rows(Q + "timeline.sql", hours=hours, grain=grain)
        if has_error(t) or not t:
            fig = message_fig("No events in this window", 260)
        else:
            fig = base_fig(260)
            for svc in sorted({r["SERVICE"] for r in t}):
                pts = [r for r in t if r["SERVICE"] == svc]
                fig.add_trace(go.Scatter(
                    x=[r["BUCKET"] for r in pts], y=[num(r["EVENTS"]) for r in pts], name=svc, mode="lines+markers",
                    line=dict(width=2, color=SERVICE_COLORS.get(svc, "#898781")),
                    marker=dict(size=8, line=dict(color="#fcfcfb", width=2),
                                symbol=["x" if num(r["ERR_COUNT"]) else "circle" for r in pts]),
                    customdata=[int(num(r["ERR_COUNT"])) for r in pts],
                    hovertemplate=svc + "<br>%{x}<br><b>%{y}</b> events · %{customdata} errors<extra></extra>"))
            fig.update_layout(showlegend=True, legend=dict(orientation="h", y=1.08, x=0, font=dict(color=INK2)))
            fig.update_xaxes(type="category")
        feed = db.rows(Q + "feed.sql", hours=hours, service=service or "", level=level or "")
        return cards, fig, [] if has_error(feed) else feed

    @app.callback(Output("lg-grid", "dashGridOptions"), Input("lg-search", "value"), prevent_initial_call=True)
    def search(text):
        from dash import Patch
        p = Patch()
        p["quickFilterText"] = text or ""
        return p

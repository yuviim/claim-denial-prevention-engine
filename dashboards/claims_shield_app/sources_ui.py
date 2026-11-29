"""
Integrations > Data sources: catalog of connected sources + self-service "Add data source".

Flow: 1 pick a type -> 2 connection details -> Connect & discover (integration service creates an Exasol
CONNECTION and lists tables) -> 3 tick tables (+ "safe for Ask AI") -> Expose: one live federated view per table.
PostgreSQL connects live; MySQL / SQL Server / Oracle / Snowflake / S3 show the exact setup SQL for a full
Exasol edition (this Exasol Personal edition cannot run JDBC imports). Only the Billing Manager may add/remove.
The password goes from the form to the integration service and into an encrypted Exasol CONNECTION - it is not
stored, logged or echoed by the app.
"""
import dash_ag_grid as dag
from dash import ALL, Input, Output, State, callback_context, dcc, html, no_update

import integrations_client as svc
from source_types import TYPES, missing, setup_sql
from ui import card, error_box, num

Q = "queries/integrations/"
DEMO = {"name": "PAYER_PORTAL", "display": "Payer portal (835 remittances)", "host": "10.88.0.1", "port": 5432,
        "database": "payer_portal", "user": "portal_reader"}


def _badge(text, kind):
    return html.Span(text, className=f"src-badge src-badge-{kind}", **{"aria-hidden": "true"})


def source_card(badge, kind, name, subtitle, mode, status, stats, actions=None):
    dot = {"ok": "● Connected", "warn": "● Attention", "off": "● Offline"}[status]
    return html.Div([
        html.Div([_badge(badge, kind),
                  html.Div([html.Div(name, className="src-name"), html.Div(subtitle, className="src-sub")],
                           className="src-title"),
                  html.Span(dot, className=f"src-status src-status-{status}")], className="src-head"),
        html.Div(mode, className="src-mode"),
        html.Div([html.Div([html.Div(v, className="src-stat-v"), html.Div(k, className="src-stat-k")],
                           className="src-stat") for k, v in stats], className="src-stats"),
        html.Div(actions, className="src-actions") if actions else None,
    ], className="src-card")


def _type_option(key, t):
    return {"value": key, "label": html.Div([
        _badge(t["badge"], key),
        html.Div([html.Div(t["label"], className="type-name"), html.Div(t["blurb"], className="type-blurb")]),
        html.Span("Live" if t["mode"] == "live" else "Setup SQL",
                  className="pill " + ("pill-live" if t["mode"] == "live" else "pill-setup")),
    ], className="type-tile")}


def field(label, comp, hint=None, cls="", required=True):
    lab = [label, html.Span(" *", className="req-mark") if required else html.Span(" optional", className="opt-mark")]
    return html.Div([html.Label(lab, htmlFor=comp.id if isinstance(comp.id, str) else None), comp,
                     html.Div(hint, className="field-hint") if hint else None], className="field " + cls)


def type_fields(kind, values=None):
    """The connection fields this source type needs (pattern-matching ids, so one form serves every type)."""
    values = values or {}
    out = []
    for f in TYPES[kind]["fields"]:
        fid = {"type": "src-field", "key": f["key"]}
        val = values.get(f["key"], f["default"])
        if f["kind"] == "select":
            comp = dcc.Dropdown(id=fid, options=f["options"], value=val, clearable=False, searchable=False,
                                className="dd")
        else:
            comp = dcc.Input(id=fid, type={"password": "password", "number": "number"}.get(f["kind"], "text"),
                             value=val, placeholder=f["placeholder"], className="input",
                             **({"autoComplete": "new-password"} if f["kind"] == "password" else {}),
                             **({"min": 1, "max": 65535} if f["key"] == "port" else {}))
        out.append(field(f["label"], comp, f["hint"], required=f["required"]))
    return out


def requirements(kind):
    t = TYPES[kind]
    live = t["mode"] == "live"
    return html.Div([
        html.Div("What you need", className="reqs-h"),
        html.Ul([html.Li(r) for r in t["requirements"]], className="reqs-list"),
        html.Div(("Connects live from this Exasol edition: Connect & discover runs right away."
                  if live else "Needs a full Exasol edition: this form generates the setup SQL to run there."),
                 className="reqs-note " + ("reqs-live" if live else "reqs-setup")),
    ])


def layout():
    common = html.Div([
        field("Source name", dcc.Input(id="src-name", type="text", placeholder="PAYER_PORTAL", className="input"),
              "Letters, digits, _ . Becomes the view prefix in Exasol"),
        field("Display name", dcc.Input(id="src-display", type="text", placeholder="Payer portal", className="input"),
              required=False),
    ], className="form-grid form-grid-2")
    add_panel = card("Add a data source", "Federate a database into Exasol: query it live next to your claims, "
                     "nothing copied", html.Div([
                         html.Div("1  Choose a source type", className="step-h"),
                         dcc.RadioItems(id="src-type", value="postgresql", className="type-tiles",
                                        options=[_type_option(k, t) for k, t in TYPES.items()]),
                         html.Div([html.Div(["2  Connection ", html.Span(id="src-type-name", className="muted")],
                                            className="step-h"),
                                   html.Button("Fill demo: payer portal", id="src-demo", n_clicks=0,
                                               className="btn btn-ghost btn-sm")], className="step-row"),
                         html.Div([
                             html.Div([common, html.Div(className="form-divider"),
                                       html.Div(id="src-fields", className="form-grid")], className="conn-form"),
                             html.Aside(id="src-reqs", className="reqs"),
                         ], className="conn-layout"),
                         html.Div(id="src-demo-note"),
                         html.Div([html.Button("Connect & discover tables", id="src-connect", n_clicks=0,
                                               className="btn btn-primary"),
                                   dcc.Loading(html.Div(id="src-connect-msg"), type="dot", color="#0f766e")],
                                  id="src-live-actions", className="apply-row"),
                         html.Div([html.Div("Setup SQL for a full Exasol edition", className="step-h"),
                                   html.P("Generated from the fields above. Secrets are never included: replace the "
                                          "<placeholders> when you run it on Exasol SaaS / on-premises.",
                                          className="card-sub"),
                                   html.Pre(id="src-sql", className="code-block")], id="src-setup", hidden=True),
                         html.Div([
                             html.Div("3  Choose tables to expose", className="step-h"),
                             html.P("Each selected table becomes a live view in schema FEDERATED. Tick “Safe for "
                                    "Ask AI” only for tables without patient data (PHI).", className="card-sub"),
                             dag.AgGrid(id="src-discovered", rowData=[], style={"height": "260px", "width": "100%"},
                                        columnDefs=[
                                            {"field": "TABLE", "headerName": "Table", "flex": 1, "minWidth": 220,
                                             "cellClass": "mono"},
                                            {"field": "COLUMNS", "headerName": "Columns", "width": 110,
                                             "type": "rightAligned"},
                                            {"field": "ROWS", "headerName": "~Rows", "width": 120, "type": "rightAligned",
                                             "valueFormatter": {"function": "d3.format(',')(params.value)"}},
                                            {"field": "ASK", "headerName": "Safe for Ask AI", "width": 150,
                                             "editable": True, "cellDataType": "boolean"},
                                            {"field": "COLUMN_LIST", "headerName": "Columns", "flex": 1.4,
                                             "minWidth": 260, "tooltipField": "COLUMN_LIST"},
                                        ],
                                        defaultColDef={"resizable": True},
                                        dashGridOptions={"rowHeight": 38, "tooltipShowDelay": 300,
                                                         "rowSelection": {"mode": "multiRow", "checkboxes": True,
                                                                          "headerCheckbox": True}}),
                             html.Div([html.Button("Expose selected tables", id="src-expose", n_clicks=0,
                                                   className="btn btn-primary"),
                                       dcc.Loading(html.Div(id="src-expose-msg"), type="dot", color="#0f766e")],
                                      className="apply-row"),
                         ], id="src-step3", hidden=True),
                     ]), className="card add-panel")
    return html.Div([
        dcc.Store(id="src-state"), dcc.Store(id="src-version", data=0), dcc.Store(id="src-pending-remove"),
        html.Div([html.Div([html.H2("Connected sources", className="h2"),
                            html.P("Everything FirstPass reads, and how: federated live, synced, or streamed.",
                                   className="card-sub")]),
                  html.Button("+ Add data source", id="src-add-open", n_clicks=0, className="btn btn-primary")],
                 className="section-head"),
        html.Div(id="src-remove-confirm"),
        html.Div(add_panel, id="src-add-panel", hidden=True),
        dcc.Loading(html.Div(id="src-catalog", className="source-grid"), type="dot", color="#0f766e"),
        card("Exposed tables", "Live views over user-added sources · query them like any Exasol table",
             html.Div(id="src-tables")),
    ])


def register(app, db):
    has_error = db.has_error
    FIELD_VALUES, FIELD_IDS = (State({"type": "src-field", "key": ALL}, "value"),
                               State({"type": "src-field", "key": ALL}, "id"))

    @app.callback(Output("src-add-panel", "hidden"), Output("src-add-open", "children"),
                  Input("src-add-open", "n_clicks"), prevent_initial_call=True)
    def toggle(n):
        opened = bool(n % 2)
        return not opened, ("× Close" if opened else "+ Add data source")

    @app.callback(Output("src-fields", "children"), Output("src-reqs", "children"), Output("src-setup", "hidden"),
                  Output("src-live-actions", "hidden"), Output("src-type-name", "children"),
                  Output("src-step3", "hidden", allow_duplicate=True), Output("src-demo", "hidden"),
                  Input("src-type", "value"), Input("src-demo", "n_clicks"), prevent_initial_call="initial_duplicate")
    def on_type(kind, _demo):
        demo = "src-demo.n_clicks" in callback_context.triggered_prop_ids and kind == "postgresql"
        values = {k: DEMO[k] for k in ("host", "port", "database", "user")} if demo else None
        live = TYPES[kind]["mode"] == "live"
        return (type_fields(kind, values), requirements(kind), live, not live,
                "· " + TYPES[kind]["label"], True, kind != "postgresql")

    @app.callback(Output("src-name", "value"), Output("src-display", "value"), Output("src-type", "value"),
                  Output("src-demo-note", "children"), Input("src-demo", "n_clicks"), prevent_initial_call=True)
    def demo(_n):
        note = html.Div(["Demo values filled. The password is in ",
                         html.Code("~/.exasol-starter-kit/credentials/payer_portal_reader_password"),
                         " (run ", html.Code("cat"), " on it in a terminal and paste it)."],
                        className="banner banner-confirm")
        return DEMO["name"], DEMO["display"], "postgresql", note

    @app.callback(Output("src-sql", "children"), Input("src-type", "value"), Input("src-name", "value"),
                  Input({"type": "src-field", "key": ALL}, "value"), FIELD_IDS)
    def sql_preview(kind, name, vals, ids):
        if TYPES[kind]["mode"] == "live":
            return no_update
        return setup_sql(kind, name, {i["key"]: v for i, v in zip(ids, vals)})

    @app.callback(Output("src-state", "data"), Output("src-discovered", "rowData"), Output("src-step3", "hidden"),
                  Output("src-connect-msg", "children"), Output({"type": "src-field", "key": "password"}, "value"),
                  Output("src-version", "data", allow_duplicate=True),
                  Input("src-connect", "n_clicks"), State("src-type", "value"), State("src-name", "value"),
                  State("src-display", "value"), FIELD_VALUES, FIELD_IDS,
                  State("persona", "value"), State("src-version", "data"), prevent_initial_call=True)
    def connect(_n, kind, name, display, vals, ids, persona, version):
        v = {i["key"]: x for i, x in zip(ids, vals)}
        warn = lambda m: (no_update, no_update, no_update, html.Div(m, className="banner banner-warn"), "",  # noqa
                          no_update)
        if persona != "billing_manager":
            return warn("Only the Billing Manager can add data sources.")
        if TYPES[kind]["mode"] != "live":
            return warn("This source type connects through the setup SQL on a full Exasol edition.")
        gaps = missing(kind, v) + ([] if name else ["Source name"]) + ([] if v.get("password") else ["Password"])
        if gaps:
            return warn("Please fill in: " + ", ".join(gaps))
        try:
            res = svc.call("/sources/connect", {"name": name, "display_name": display, "type": kind,
                                                "host": v.get("host") or "", "port": v.get("port"),
                                                "database": v.get("database") or "", "user": v.get("user") or "",
                                                "password": v.get("password") or "", "sslmode": v.get("sslmode"),
                                                "schema": v.get("schema") or "", "actor": persona})
        except svc.IntegrationError as e:
            db.log("source_connect_failed", "WARN", actor=persona, details={"source": name, "error": str(e)})
            return warn(f"✗ {e}")
        rows = [{"KEY": f"{t['schema']}.{t['table']}", "SCHEMA": t["schema"], "TABLE_NAME": t["table"],
                 "TABLE": f"{t['schema']}.{t['table']}", "COLUMNS": len(t["columns"]), "ROWS": t["est_rows"],
                 "ASK": False, "COLUMN_LIST": ", ".join(c["name"] for c in t["columns"])} for t in res["tables"]]
        msg = html.Div(f"✓ Connected to {res['name']}: {len(rows)} table(s) found in {res['ms'] / 1000:.1f}s. "
                       "Choose what to expose below.", className="banner banner-ok")
        return {"name": res["name"]}, rows, False, msg, "", (version or 0) + 1

    @app.callback(Output("src-expose-msg", "children"), Output("src-version", "data", allow_duplicate=True),
                  Input("src-expose", "n_clicks"), State("src-discovered", "selectedRows"),
                  State("src-discovered", "rowData"), State("src-state", "data"), State("persona", "value"),
                  State("src-version", "data"), prevent_initial_call=True)
    def expose(_n, selected, rows, state, persona, version):
        if persona != "billing_manager":
            return html.Div("Only the Billing Manager can expose tables.", className="banner banner-warn"), no_update
        if not state or not selected:
            return html.Div("Select at least one table.", className="banner banner-warn"), no_update
        ask = {r["KEY"]: bool(r.get("ASK")) for r in rows or []}       # edited checkbox values live in rowData
        tables = [{"schema": r["SCHEMA"], "table": r["TABLE_NAME"], "ask_visible": ask.get(r["KEY"], False)}
                  for r in selected]
        try:
            res = svc.call("/sources/expose", {"name": state["name"], "tables": tables, "actor": persona})
        except svc.IntegrationError as e:
            return html.Div(f"✗ {e}", className="banner banner-warn"), no_update
        first = res["exposed"][0]["view"]
        return html.Div([
            html.Div(f"✓ {len(res['exposed'])} live view(s) created in {res['ms'] / 1000:.1f}s:"),
            html.Ul([html.Li([html.Code(e["view"]), f" — {e['rows']:,} rows, {e['columns']} columns",
                              " · visible to Ask AI" if e["ask_visible"] else " · hidden from Ask AI"])
                     for e in res["exposed"]], className="result-list"),
            html.Div(["Try it in Ask FirstPass › Write SQL: ", html.Code(f"SELECT * FROM {first} LIMIT 10")],
                     className="card-sub")], className="banner banner-ok banner-block"), (version or 0) + 1

    @app.callback(Output("src-catalog", "children"), Output("src-tables", "children"),
                  Input("src-version", "data"), Input("in-refresh", "n_clicks"))
    def catalog(_v, _n):
        cards = []
        n_claims = db.row(Q + "core_counts.sql")
        if not has_error(n_claims):
            cards.append(source_card("Ex", "exasol", "Exasol", "Analytics engine · system of record for FirstPass",
                                     "Core · in-database ML scoring", "ok",
                                     [("claims", f"{int(num(n_claims['CLAIMS'])):,}"),
                                      ("scored", f"{int(num(n_claims['SCORED'])):,}")]))
        e = db.row(Q + "ehr_status.sql")
        cards.append(source_card("PG", "postgresql", "Hospital EHR", "PostgreSQL · ehr database",
                                 "Live federation · EHR_FETCH", "off" if has_error(e) else "ok",
                                 [] if has_error(e) else [("prior auths", f"{int(num(e['AUTHS'])):,}"),
                                                          ("documents", f"{int(num(e['DOCUMENTS'])):,}")]))
        f = db.row(Q + "fhir_status.sql")
        if not has_error(f) and f:
            age = num(f.get("AGE_S"))
            cards.append(source_card("FH", "fhir", "EHR via FHIR R4", f["BASE_URL"].replace("http://", ""),
                                     "Sync every 15 min · SMART Backend Services",
                                     "ok" if f["RUN_STATUS"] == "OK" and age < 1800 else "warn",
                                     [("patients", f"{int(num(f['RESOLVED'])):,}"),
                                      ("last sync", f"{age / 60:.0f} min ago" if age >= 60 else f"{age:.0f} s ago")]))
        k = db.row(Q + "stream_kpis.sql")
        if not has_error(k):
            secs = k.get("SECS_SINCE_HEARTBEAT")
            running = secs is not None and num(secs) < 150
            cards.append(source_card("Kf", "kafka", "Kafka", "claims.submitted → scored / alerts",
                                     "Streaming · scored in-database", "ok" if running else "off",
                                     [("claims streamed", f"{int(num(k['STREAMED_TOTAL'])):,}"),
                                      ("p50 latency", f"{num(k.get('P50_E2E_MS')) / 1000:.1f}s"
                                       if k.get("P50_E2E_MS") else "—")]))
        reg = db.rows(Q + "registry.sql")
        for r in [] if has_error(reg) else reg:
            cards.append(source_card(
                TYPES.get(r["SOURCE_TYPE"], {}).get("badge", "DB"), r["SOURCE_TYPE"], r["DISPLAY_NAME"],
                f"{TYPES.get(r['SOURCE_TYPE'], {}).get('label', r['SOURCE_TYPE'])} · {r['HOST']}:{int(num(r['PORT']))}/{r['DATABASE_NAME']}",
                f"Live federation · added by {r['CREATED_BY']} {r['CREATED_AT']}",
                "ok" if r["SOURCE_STATUS"] == "ACTIVE" else "warn",
                [("tables", f"{int(num(r['TABLES_EXPOSED'])):,}"), ("rows", f"{int(num(r['TOTAL_ROWS'])):,}")],
                [html.Button("Remove", id={"type": "src-remove", "index": r["SOURCE_NAME"]}, n_clicks=0,
                             className="btn btn-sm btn-danger-ghost")]))
        tabs = db.rows(Q + "registry_tables.sql")
        if has_error(tabs):
            table = error_box(tabs[0]["_error"])
        elif not tabs:
            table = html.P("No user-added tables yet. Use “+ Add data source”.", className="empty")
        else:
            table = dag.AgGrid(rowData=tabs, style={"height": f"{min(60 + 38 * len(tabs), 320)}px", "width": "100%"},
                               columnDefs=[{"field": "VIEW_NAME", "headerName": "Exasol view", "flex": 1.2,
                                            "cellClass": "mono"},
                                           {"field": "SOURCE_TABLE", "headerName": "Source table", "flex": 1,
                                            "cellClass": "mono"},
                                           {"field": "COLUMNS_N", "headerName": "Columns", "width": 100,
                                            "type": "rightAligned"},
                                           {"field": "ROWS_N", "headerName": "Rows", "width": 110, "type": "rightAligned",
                                            "valueFormatter": {"function": "d3.format(',')(params.value)"}},
                                           {"field": "ASK_VISIBLE", "headerName": "Ask AI", "width": 170},
                                           {"field": "EXPOSED_BY", "headerName": "Added by", "width": 140}],
                               defaultColDef={"resizable": True, "sortable": True}, dashGridOptions={"rowHeight": 38})
        return cards, table

    @app.callback(Output("src-remove-confirm", "children"), Output("src-pending-remove", "data"),
                  Input({"type": "src-remove", "index": ALL}, "n_clicks"), prevent_initial_call=True)
    def ask_remove(clicks):
        trig = callback_context.triggered_id
        if not trig or not any(clicks):
            return no_update, no_update
        name = trig["index"]
        return html.Div([
            html.Span(f"Remove {name}? This drops its live views and the Exasol connection. The source database "
                      "itself is not touched."),
            html.Button(f"Yes, remove {name}", id="src-remove-yes", n_clicks=0, className="btn btn-sm btn-danger"),
            html.Button("Cancel", id="src-remove-no", n_clicks=0, className="btn btn-sm"),
        ], className="banner banner-warn"), name

    @app.callback(Output("src-remove-confirm", "children", allow_duplicate=True),
                  Output("src-version", "data", allow_duplicate=True),
                  Input("src-remove-yes", "n_clicks"), Input("src-remove-no", "n_clicks"),
                  State("src-pending-remove", "data"), State("persona", "value"), State("src-version", "data"),
                  prevent_initial_call=True)
    def do_remove(yes, no, name, persona, version):
        if not (yes or no):                      # buttons just appeared (initial firing): ignore
            return no_update, no_update
        if callback_context.triggered_id == "src-remove-no":
            return None, no_update
        if persona != "billing_manager":
            return html.Div("Only the Billing Manager can remove sources.", className="banner banner-warn"), no_update
        try:
            res = svc.call("/sources/remove", {"name": name, "actor": persona})
        except svc.IntegrationError as e:
            return html.Div(f"✗ {e}", className="banner banner-warn"), no_update
        return html.Div(f"✓ {name} removed ({res['views_dropped']} view(s) dropped).",
                        className="banner banner-ok"), (version or 0) + 1

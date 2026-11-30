"""
Integrations > Import data: load a customer's own files.

  837P  claims (professional) from the billing system / clearinghouse -> scored before submission
  835   remittance advice (ERA) -> claims PAID / DENIED, denials with CARC/RARC, every adjustment
  CSV   billing-system extracts (claims or remittances), columns auto-mapped, templates provided

Flow: drop a file -> the local import service parses + validates it (nothing is written) -> preview with
counts, per-record errors and warnings, sample rows -> Load (one transaction) -> claims re-scored in Exasol.
The app never writes claims itself: the import service runs as a separate least-privilege DB user. Files are not
stored (only their SHA-256, so the same file can't be loaded twice); names / DOB are never kept.
"""
import dash_ag_grid as dag
from dash import ALL, Input, Output, State, dcc, html, no_update

import integrations_client as svc
from ui import card, error_box, num

Q = "queries/integrations/"
TEMPLATES = {
    "claims": ("firstpass_claims_template.csv",
               "Claim Number,Line,Member ID,Payer ID,Rendering NPI,CPT,Modifier,Diagnosis,Units,POS,Charge,"
               "Date of Service,Auth Number\n"
               "PCN0001,1,UHC702692814,UHC,1576117190,99213,,E11.9,1,11,140.82,11/10/2026,\n"),
    "remits": ("firstpass_remittances_template.csv",
               "Claim Number,Line,Paid,Paid Date,Group Code,Reason Code,Remark Code,Charge\n"
               "PCN0001,1,0.00,11/29/2026,CO,197,N54,140.82\n"),
}
KIND_LABEL = {"837P": "837P claims", "835": "835 remittance", "CSV_CLAIMS": "CSV claims", "CSV_REMITS": "CSV remittances",
              "CSV": "CSV"}
FIELD_LABEL = {"claim_ref": "Claim number", "line_no": "Line number", "member_id": "Member ID", "payer": "Payer",
               "npi": "Rendering NPI", "cpt": "CPT / HCPCS", "modifier": "Modifier", "icd": "Diagnosis (ICD-10)",
               "units": "Units", "pos": "Place of service", "charge": "Charge", "service_date": "Date of service",
               "prior_auth": "Prior auth number", "paid": "Paid amount", "adjudication_date": "Paid / remit date",
               "carc": "Reason code (CARC)", "group": "Group code", "rarc": "Remark code (RARC)"}


def layout():
    return html.Div([
        dcc.Store(id="imp-preview"), dcc.Store(id="imp-version", data=0), dcc.Download(id="imp-download"),
        html.Div([html.Div([html.H2("Import data", className="h2"),
                            html.P("Load your own claims and remittances: X12 837P, X12 835 (ERA) or CSV extracts "
                                   "from your billing system or clearinghouse.", className="card-sub")]),
                  html.Div([html.Button("CSV template: claims", id="imp-tpl-claims", n_clicks=0, className="btn btn-sm"),
                            html.Button("CSV template: remittances", id="imp-tpl-remits", n_clicks=0,
                                        className="btn btn-sm")], className="btn-row")], className="section-head"),
        html.Div([
            dcc.Upload(id="imp-upload", multiple=False, max_size=25 * 1024 * 1024, className="dropzone",
                       accept=".x12,.edi,.txt,.837,.835,.csv,.tsv", children=html.Div([
                           html.Div("⇧", className="dz-icon", **{"aria-hidden": "true"}),
                           html.Div([html.B("Drop a file here"), " or click to choose"], className="dz-title"),
                           html.Div("837P claims · 835 remittances · CSV · up to 25 MB. Nothing is "
                                    "written until you click Load.", className="dz-sub")])),
            html.Div([
                html.Div("What happens to the file", className="reqs-h"),
                html.Ul([html.Li("Parsed and validated on this machine; you see every problem before loading"),
                         html.Li("Patients matched by member ID, providers by NPI, payers by ID or name"),
                         html.Li("Names, dates of birth and addresses are never stored"),
                         html.Li("Loaded in one transaction by a separate least-privilege database user"),
                         html.Li("The same file can't be loaded twice (SHA-256 check)")], className="reqs-list"),
                html.Div("Sample files: ingest/samples/ in the repository (synthetic).",
                         className="reqs-note reqs-setup"),
            ], className="reqs"),
        ], className="conn-layout"),
        dcc.Loading(html.Div(id="imp-result"), type="dot", color="#0f766e"),
        card("Import history", "Every loaded file · no file content is kept",
             dcc.Loading(html.Div(id="imp-history"), type="dot", color="#0f766e")),
    ])


def _stat(label, value, tone=""):
    return html.Div([html.Div(value, className="src-stat-v " + tone), html.Div(label, className="src-stat-k")],
                    className="imp-stat")


def _preview_view(p, persona):
    kind = p.get("kind")
    st = p.get("stats", {})
    head = html.Div([
        html.Span(KIND_LABEL.get(kind, kind), className="pill pill-live" if p.get("loadable") else "pill pill-setup"),
        html.Span(p.get("filename"), className="imp-file"),
        html.Span(f"SHA-256 {p.get('sha256', '')[:12]}…", className="muted mono-sm"),
    ], className="imp-head")
    parts = [head]
    if p.get("already_loaded"):
        parts.append(html.Div(f"⚠ This exact file was already loaded (batch {p['already_loaded']}).",
                              className="banner banner-warn"))
    if p.get("needs_mapping"):
        c = p["csv"]
        opts = [{"label": h, "value": h} for h in c["headers"]]
        parts += [
            html.Div(["CSV with ", html.B(f"{st.get('rows', 0):,} rows"), ". Map its columns to FirstPass fields ",
                      "(required fields marked *):"], className="card-sub"),
            html.Div([html.Label("This file contains"),
                      dcc.RadioItems(id="imp-target", value=c["target"], inline=True, className="seg seg-sm",
                                     options=[{"label": "Claims", "value": "claims"},
                                              {"label": "Remittances", "value": "remits"}])], className="field"),
            html.Div([html.Div([html.Label([FIELD_LABEL.get(f["field"], f["field"]),
                                            html.Span(" *", className="req-mark") if f["required"] else None]),
                                dcc.Dropdown(id={"type": "imp-map", "field": f["field"]}, options=opts,
                                             value=c["mapping"].get(f["field"]), placeholder="— not in file —",
                                             className="dd")], className="field")
                      for f in c["fields"]], className="form-grid"),
            html.Div(html.Button("Check mapping", id="imp-remap", n_clicks=0, className="btn btn-primary"),
                     className="apply-row"),
        ]
        return card("Preview", "Nothing has been written yet", html.Div(parts))
    if kind in ("837P", "CSV_CLAIMS"):
        stats = [_stat("claims", f"{int(st.get('claims', 0)):,}"),
                 _stat("service lines" if kind == "837P" else "rows", f"{int(st.get('lines', st.get('rows', 0))):,}"),
                 _stat("valid", f"{int(st.get('valid', 0)):,}", "tone-good"),
                 _stat("with errors", f"{int(st.get('invalid', 0)):,}", "tone-bad" if st.get("invalid") else ""),
                 _stat("already imported", f"{int(st.get('already_imported', 0)):,}")]
        n_load, noun = int(st.get("valid", 0)), "claim lines"
    else:
        stats = [_stat("claim payments", f"{int(st.get('claim_payments', st.get('rows', 0))):,}"),
                 _stat("lines matched", f"{int(st.get('lines_matched', 0)):,}", "tone-good"),
                 _stat("denied lines", f"{int(st.get('denied_lines', 0)):,}", "tone-bad" if st.get("denied_lines") else ""),
                 _stat("unmatched / errors", f"{int(st.get('invalid', 0)):,}", "tone-bad" if st.get("invalid") else "")]
        if st.get("payment_amount") is not None:
            stats.append(_stat("payment", f"${num(st['payment_amount']):,.2f}"))
        n_load, noun = int(st.get("lines_matched", 0)), "remittance lines"
    parts.append(html.Div(stats, className="imp-stats"))
    if kind == "835" and st.get("check_number"):
        parts.append(html.P(f"Payer {st.get('payer') or '—'} · check/EFT {st['check_number']} · paid "
                            f"{st.get('payment_date') or '—'}", className="card-sub"))
    errs, warns = p.get("errors", []), p.get("warnings", [])
    if errs:
        parts.append(html.Div([html.Div(f"{len(errs)} record(s) can't be loaded and will be skipped:",
                                        className="step-h"), _issues_grid(errs, "err")]))
    if warns:
        parts.append(html.Details([html.Summary(f"{len(warns)} warning(s) — these records still load"),
                                   _issues_grid(warns, "warn")], className="details"))
    if p.get("sample"):
        cols = list(p["sample"][0].keys())
        parts.append(html.Div([html.Div("Sample of what will be loaded", className="step-h"),
                               dag.AgGrid(rowData=p["sample"], columnDefs=[{"field": c, "headerName": c.replace("_", " ")
                                                                            .title(), "minWidth": 110, "flex": 1}
                                                                           for c in cols],
                                          defaultColDef={"resizable": True},
                                          style={"height": f"{min(60 + 34 * len(p['sample']), 330)}px", "width": "100%"},
                                          dashGridOptions={"rowHeight": 34})]))
    if p.get("loadable") and not p.get("already_loaded"):
        claims = kind in ("837P", "CSV_CLAIMS")
        parts.append(html.Div([
            dcc.RadioItems(id="imp-mode", value="PENDING", className="seg seg-sm", inline=True,
                           options=[{"label": "New claims: score before submission", "value": "PENDING"},
                                    {"label": "History: already submitted", "value": "SUBMITTED"}],
                           style={} if claims else {"display": "none"}),
            html.Button(f"Load {n_load:,} {noun}", id="imp-load", n_clicks=0, className="btn btn-primary",
                        disabled=persona != "billing_manager"),
            html.Span("Only the Billing Manager can load data" if persona != "billing_manager" else "",
                      className="card-sub"),
        ], className="apply-row"))
    else:
        parts.append(html.Div(dcc.RadioItems(id="imp-mode", value="PENDING", options=[], style={"display": "none"}),
                              hidden=True))
        parts.append(html.Button(id="imp-load", n_clicks=0, hidden=True))
    return card("Preview", "Validated against your payers, providers, eligibility and code reference · "
                "nothing has been written yet", html.Div(parts))


def _issues_grid(items, kind):
    return dag.AgGrid(rowData=items, columnDefs=[{"field": "where", "headerName": "Where", "width": 140,
                                                   "cellClass": "mono"},
                                                  {"field": "message", "headerName": "Problem", "flex": 1,
                                                   "tooltipField": "message",
                                                   "cellClass": "issue-err" if kind == "err" else "issue-warn"}],
                      defaultColDef={"resizable": True}, dashGridOptions={"rowHeight": 32, "tooltipShowDelay": 300},
                      style={"height": f"{min(48 + 32 * len(items), 260)}px", "width": "100%"})


def register(app, db):
    has_error = db.has_error

    @app.callback(Output("imp-download", "data"), Input("imp-tpl-claims", "n_clicks"),
                  Input("imp-tpl-remits", "n_clicks"), prevent_initial_call=True)
    def template(c, r):
        from dash import ctx
        name, content = TEMPLATES["claims" if ctx.triggered_id == "imp-tpl-claims" else "remits"]
        return dict(content=content, filename=name)

    @app.callback(Output("imp-preview", "data"), Output("imp-result", "children"),
                  Input("imp-upload", "contents"), State("imp-upload", "filename"), State("persona", "value"),
                  prevent_initial_call=True)
    def on_upload(contents, filename, persona):
        if not contents:
            return no_update, no_update
        b64 = contents.split(",", 1)[1] if "," in contents else contents
        try:
            p = svc.call_import("/import/preview", {"filename": filename or "upload", "content_b64": b64})
        except svc.IntegrationError as e:
            db.log("import_preview_failed", "WARN", actor=persona, details={"file": filename, "error": str(e)})
            return None, html.Div(f"✗ {filename}: {e}", className="banner banner-warn")
        db.log("import_previewed", actor=persona, details={"file": filename, "kind": p.get("kind"),
                                                           "stats": p.get("stats")})
        return {"token": p.get("token"), "kind": p.get("kind")}, _preview_view(p, persona)

    @app.callback(Output("imp-preview", "data", allow_duplicate=True),
                  Output("imp-result", "children", allow_duplicate=True),
                  Input("imp-remap", "n_clicks"), State("imp-upload", "contents"), State("imp-upload", "filename"),
                  State("imp-target", "value"), State({"type": "imp-map", "field": ALL}, "value"),
                  State({"type": "imp-map", "field": ALL}, "id"), State("persona", "value"),
                  prevent_initial_call=True)
    def remap(n, contents, filename, target, values, ids, persona):
        if not n or not contents:
            return no_update, no_update
        mapping = {i["field"]: v for i, v in zip(ids, values) if v}
        b64 = contents.split(",", 1)[1]
        try:
            p = svc.call_import("/import/preview", {"filename": filename, "content_b64": b64, "target": target,
                                                    "mapping": mapping})
        except svc.IntegrationError as e:
            return no_update, html.Div(f"✗ {e}", className="banner banner-warn")
        return {"token": p.get("token"), "kind": p.get("kind")}, _preview_view(p, persona)

    @app.callback(Output("imp-result", "children", allow_duplicate=True), Output("imp-version", "data"),
                  Output("imp-upload", "contents"),
                  Input("imp-load", "n_clicks"), State("imp-preview", "data"), State("imp-mode", "value"),
                  State("persona", "value"), State("imp-version", "data"), prevent_initial_call=True)
    def do_load(n, prev, mode, persona, version):
        if not n or not prev or not prev.get("token"):
            return no_update, no_update, no_update
        if persona != "billing_manager":
            return html.Div("Only the Billing Manager can load data.", className="banner banner-warn"), no_update, \
                no_update
        try:
            res = svc.call_import("/import/load", {"token": prev["token"], "mode": mode or "PENDING", "actor": persona})
        except svc.IntegrationError as e:
            return html.Div(f"✗ {e}", className="banner banner-warn"), no_update, no_update
        rescored = ""
        if res.get("inserted"):
            rs = db.run("actions/rescore.sql")
            rescored = " Pending queue re-scored in Exasol." if not has_error(rs) else \
                f" Re-score failed: {rs[0].get('_error', '')[:200]}"
        if res["kind"] in ("837P", "CSV_CLAIMS"):
            what = f"{res['inserted']:,} claim lines loaded as {(mode or 'PENDING').lower()}."
            nxt = [html.A("Open the Pre-Submit Queue →", href=f"{db.base}queue", className="link-strong")]
        else:
            what = f"{res['updated']:,} claim lines updated from the remittance, {res['denials']:,} denials recorded."
            nxt = [html.A("Open Appeals →", href=f"{db.base}appeals", className="link-strong"), " · ",
                   html.A("Denial Analytics →", href=f"{db.base}denial-analytics", className="link-strong")]
        return html.Div([html.Div([html.B("✓ Loaded. "), what + rescored,
                                   f" Batch {res['batch_id']} in {res['ms'] / 1000:.1f}s."]), html.Div(nxt)],
                        className="banner banner-ok banner-block"), (version or 0) + 1, None

    @app.callback(Output("imp-history", "children"), Input("imp-version", "data"), Input("in-tabs", "value"))
    def history(_v, tab):
        if tab != "import":
            return no_update
        rows = db.rows(Q + "import_batches.sql")
        if has_error(rows):
            return error_box(rows[0]["_error"])
        if not rows:
            return html.P("No files imported yet.", className="empty")
        return dag.AgGrid(rowData=rows, style={"height": f"{min(60 + 36 * len(rows), 360)}px", "width": "100%"},
                          columnDefs=[{"field": "LOADED_AT", "headerName": "Loaded", "width": 150, "cellClass": "mono"},
                                      {"field": "FILE_NAME", "headerName": "File", "flex": 1, "minWidth": 180},
                                      {"field": "FILE_TYPE", "headerName": "Type", "width": 120},
                                      {"field": "LOAD_MODE", "headerName": "Mode", "width": 110},
                                      {"field": "INSERTED", "headerName": "Inserted", "width": 100, "type": "rightAligned"},
                                      {"field": "UPDATED", "headerName": "Updated", "width": 100, "type": "rightAligned"},
                                      {"field": "DENIALS", "headerName": "Denials", "width": 95, "type": "rightAligned"},
                                      {"field": "SKIPPED", "headerName": "Skipped", "width": 95, "type": "rightAligned"},
                                      {"field": "LOADED_BY", "headerName": "By", "width": 140},
                                      {"field": "SECONDS", "headerName": "Seconds", "width": 95, "type": "rightAligned"}],
                          defaultColDef={"resizable": True, "sortable": True}, dashGridOptions={"rowHeight": 36})

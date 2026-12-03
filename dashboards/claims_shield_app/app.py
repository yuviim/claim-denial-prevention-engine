"""
FirstPass (Claims Shield project) — hosted Dash app on Dash Server (profile bound in dash-app.json).

  app.py                     shell: sidebar, persona switch, routing, data-access wrapper
  ui.py                      shared tokens, formatting, components
  screen_command_center.py   Screen 1 - Command Center
  screen_queue.py            Screen 2 - Pre-Submit Scoring Queue (fix / review / submit)
  queries/**.sql             read SQL (smoke-tested by Dash Server before every promotion)
  actions/*.sql              write SQL -> Lua scripts with the business rules (see actions/README.md)

Hosted-app rules: no queries at import time or in create_dash_app(); every SQL file runs through
the server-held profile; every result is checked with has_error(); no credentials in source.
"""
import importlib.util
import json
import time
from pathlib import Path
from urllib.parse import parse_qs

from dash import Dash, Input, Output, dcc, html

import screen_appeals
import screen_ask
import screen_claim_detail
import screen_command_center
import screen_denial_analytics
import screen_integrations
import screen_logs
import screen_model_health
import screen_rules
import screen_queue
from ui import APP_NAME, APP_TAGLINE, GROUPS, PERSONAS, SCREENS, num, placeholder

_HELPER_SPEC = importlib.util.spec_from_file_location(
    "dash_server_generated_exasol_helper", Path(__file__).with_name("dash_server_exasol.py"))
assert _HELPER_SPEC is not None and _HELPER_SPEC.loader is not None
_HELPER = importlib.util.module_from_spec(_HELPER_SPEC)
_HELPER_SPEC.loader.exec_module(_HELPER)

SCREEN_MODULES = {"command-center": screen_command_center, "queue": screen_queue,
                  "claim-detail": screen_claim_detail, "denial-analytics": screen_denial_analytics,
                  "appeals": screen_appeals, "ask-shield": screen_ask,
                  "integrations": screen_integrations, "logs": screen_logs,
                  "model-health": screen_model_health, "rules": screen_rules}


class Db:
    """
    Thin wrapper over the Dash Server runtime helpers, bound to this app's server + profile.
    Logs to STARTER_KIT.SHIELD_LOG (service 'dash-app') automatically: every write action with its outcome
    and latency, and every query error. Free text (letters, notes) is never logged: it could contain PHI.
    """
    NOT_LOGGED = {"text", "note", "details", "enclosures"}

    def __init__(self, server, metadata, base):
        self.server, self.metadata, self.base = server, metadata, base   # base = mount path, e.g. /apps/claims-shield/

    def has_error(self, rows):
        return _HELPER.has_error(rows)

    def _release_after_request(self):
        """
        Work around a Dash Server connection leak: its ExasolConnectionManager caches one pyexasol session per
        thread, but the threaded WSGI server runs every request on a NEW thread and nothing calls
        close_all_for_thread(), so each callback request leaks a session until the Exasol licence limit
        (20 parallel connections on Exasol Personal) is exhausted. We register - once per request - an
        after_this_request hook that closes this thread's sessions. Reuse within the request is kept.
        """
        try:
            from flask import after_this_request, g, has_request_context
            if not has_request_context() or g.get("_cs_release_registered"):
                return
            g._cs_release_registered = True
            manager = self.server.extensions["exasol_dashboard_service"].connection_manager

            @after_this_request
            def _close_sessions(response):
                try:
                    manager.close_all_for_thread()
                except Exception:
                    pass
                return response
        except Exception:
            pass

    def log(self, event, level="INFO", claim_id=None, actor=None, duration_ms=None, tokens_in=None,
            tokens_out=None, cost_usd=None, details=None):
        """Best effort: a logging failure must never break the UI."""
        self._release_after_request()

        def s(v, fmt="{}"):
            return "" if v is None else fmt.format(v)
        try:
            _HELPER.load_rows(self.server, self.metadata, __file__, "actions/log_event.sql", params={
                "service": "dash-app", "level": level, "event": event[:60], "claim_id": s(claim_id),
                "actor": s(actor), "duration_ms": s(duration_ms, "{:.1f}"), "tokens_in": s(tokens_in),
                "tokens_out": s(tokens_out), "cost_usd": s(cost_usd, "{:.6f}"),
                "details": json.dumps(details or {}, default=str)[:19000]})
        except Exception:
            pass

    def _rows_logged(self, loader, path, params):
        self._release_after_request()
        out = loader(self.server, self.metadata, __file__, path, params=params)
        if self.has_error(out):
            err = (out[0] if isinstance(out, list) else out).get("_error", "")
            self.log("query_error", "ERROR", details={"sql_file": path, "error": str(err)[:1000]})
        return out

    def rows(self, path, **params):
        return self._rows_logged(_HELPER.load_rows, path, params)

    def row(self, path, **params):
        return self._rows_logged(_HELPER.load_row, path, params)

    def run(self, path, **params):
        """Execute a write statement from actions/ (EXECUTE SCRIPT ... RETURNS TABLE), log outcome + latency."""
        self._release_after_request()
        t0 = time.perf_counter()
        out = _HELPER.load_rows(self.server, self.metadata, __file__, path, params=params)
        ms = (time.perf_counter() - t0) * 1000
        if self.has_error(out):
            level, outcome, msg = "ERROR", "ERROR", str(out[0].get("_error", ""))[:1000]
        else:
            first = {k.upper(): v for k, v in (out[0].items() if out else {})}
            outcome = first.get("OUTCOME", "OK")
            level = "WARN" if outcome == "REJECTED" else "INFO"
            msg = first.get("MSG")
        if not path.endswith("log_event.sql"):
            self.log("action:" + Path(path).stem, level, claim_id=params.get("claim_id"), actor=params.get("actor"),
                     duration_ms=ms, details={"outcome": outcome, "msg": msg,
                                              "params": {k: v for k, v in params.items() if k not in self.NOT_LOGGED}})
        return out


def create_dash_app(server, url_base_pathname, metadata):
    base = url_base_pathname.rstrip("/") + "/"
    app = Dash(
        __name__,
        server=server,
        routes_pathname_prefix="/",
        requests_pathname_prefix=base,
        title=APP_NAME,
        external_stylesheets=["https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap"],
        # Dash Server loads app.py via importlib, so Dash can't infer the assets dir from __name__
        assets_folder=str(Path(__file__).resolve().with_name("assets")),
        suppress_callback_exceptions=True,  # screens are rendered by the router callback
    )
    db = Db(server, metadata, base)

    app.layout = html.Div([
        dcc.Location(id="url", refresh=False),
        dcc.Interval(id="init", interval=500, max_intervals=1),
        html.Aside([
            dcc.Link([html.Span(className="logo-mark", **{"aria-hidden": "true"}),
                      html.Span([html.Span(APP_NAME, className="brand-name"),
                                 html.Span(APP_TAGLINE, className="brand-tag")], className="brand-text")],
                     href=base, className="brand"),
            html.Nav(id="nav", className="nav", **{"aria-label": "Main"}),
            html.Div([
                html.Div([html.Label("Viewing as", htmlFor="persona"),
                          dcc.Dropdown(id="persona", value="billing_manager", clearable=False, searchable=False,
                                       options=[{"label": p["label"], "value": k} for k, p in PERSONAS.items()],
                                       className="dd dd-persona")], className="viewer"),
                html.Div([html.Label("Coder", htmlFor="coder"),
                          dcc.Dropdown(id="coder", options=[], value=None, clearable=False,
                                       placeholder="Select coder", className="dd")],
                         id="coder-wrap", className="viewer", style={"display": "none"}),
                html.Div([html.Span("Powered by ", className="muted"), html.B("Exasol"), html.Br(),
                          html.Span("In-database ML \u00b7 MCP \u00b7 Kafka", className="muted")], className="aside-credit"),
            ], className="aside-foot"),
        ], className="sidebar"),
        html.Main([
            html.Header([
                html.Div([html.Div(id="page-eyebrow", className="eyebrow"), html.H1(id="page-title"),
                          html.P(id="page-desc", className="page-desc"), html.Div(id="asof", className="asof")]),

            ], className="topbar"),
            html.Div(id="page"),
        ], className="main"),
    ], className="shell")

    # ---------------- routing + persona access ----------------
    @app.callback(Output("nav", "children"), Output("page", "children"), Output("page-title", "children"),
                  Output("page-eyebrow", "children"), Output("page-desc", "children"),
                  Output("coder-wrap", "style"), Input("url", "pathname"), Input("url", "search"),
                  Input("persona", "value"))
    def route(pathname, search, persona):
        params = {k: v[0] for k, v in parse_qs((search or "").lstrip("?")).items()}
        p = PERSONAS.get(persona, PERSONAS["billing_manager"])
        slug = (pathname or "")[len(base):].strip("/") if (pathname or "").startswith(base) else ""
        slug = slug or "command-center"
        nav = []
        for gid, glabel in GROUPS:                    # grouped sidebar; empty groups hidden per persona
            items = [(sl, lb) for sl, lb, g, _ in SCREENS if g == gid and sl in p["screens"]]
            if not items:
                continue
            nav.append(html.Div([
                html.Div(glabel, className="nav-group-label"),
                *[dcc.Link([html.Span(className=f"nav-icon i-{sl}", **{"aria-hidden": "true"}),
                            html.Span(lb, **({"aria-current": "page"} if sl == slug else {}))],
                           href=base + sl, className="nav-link" + (" active" if sl == slug else ""))
                  for sl, lb in items],
            ], className="nav-group"))
        links = nav
        coder_style = {"display": "block"} if persona == "coder" else {"display": "none"}
        meta = {sl: (lb, g, d) for sl, lb, g, d in SCREENS}
        label, group, desc = meta.get(slug, ("Not found", "", ""))
        eyebrow = dict(GROUPS).get(group, "")
        if slug not in p["screens"]:
            page = html.Div([html.H2("Not available for this persona"),
                             html.P(f"The {p['label']} persona does not have access to {label}.",
                                    className="card-sub")], className="card placeholder")
        elif slug in SCREEN_MODULES:
            page = SCREEN_MODULES[slug].layout(params)
        else:
            page = placeholder(label)
        return links, page, label, eyebrow, desc, coder_style

    @app.callback(Output("coder", "options"), Output("coder", "value"), Input("init", "n_intervals"))
    def load_coders(_):
        coders = db.rows("queries/command_center/filter_coders.sql")
        if db.has_error(coders):
            return [], None
        opts = [{"label": f"{r['OPT_LABEL']} · {int(num(r['CLAIMS'])):,} claims", "value": r["OPT_VALUE"]}
                for r in coders]
        return opts, (opts[0]["value"] if opts else None)

    for module in SCREEN_MODULES.values():
        module.register(app, db)
    return app

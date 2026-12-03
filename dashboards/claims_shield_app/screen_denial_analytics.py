"""
Screen 4 - Denial Analytics (Billing Manager + CFO; aggregate only - no claim rows, no PHI).

Before vs after the Claims Shield go-live, by date of service. Default comparison uses MATCHED
windows (same length either side of go-live) so volumes and dollars are comparable; rates are
normalised per 1,000 adjudicated claims. Claims < 30 days old are excluded (not yet adjudicated).
"""
import dash_ag_grid as dag
import plotly.graph_objects as go
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

from ui import (LOADER, GOOD_TEXT, CRITICAL, INK2, MUTED, SERIES_1, base_fig, card, error_box, kpi, message_fig, num,
                pct, usd)

Q = "queries/denial_analytics/"
GO_LIVE = "2026-05-31"
PRE_COLOR, POST_COLOR = "#a9a8a2", SERIES_1


def _per_k(n, d):
    d = num(d)
    return None if d == 0 else num(n) / d * 1000


def _chg(pre, post):
    return None if not pre else (post - pre) / pre


# ------------------------------------------------------------------------------------------
# Layout
# ------------------------------------------------------------------------------------------
def layout(params=None):
    return html.Div([
        html.Div([
            html.Div([html.Label("Payer", htmlFor="da-payer"),
                      dcc.Dropdown(id="da-payer", options=[], value=None, placeholder="All payers", className="dd")],
                     className="filter filter-payer"),
            html.Div([html.Label("Comparison", htmlFor="da-window"),
                      dcc.RadioItems(id="da-window", value="matched", inline=True, className="seg",
                                     options=[{"label": "Matched windows", "value": "matched"},
                                              {"label": "Full history", "value": "full"}])], className="filter"),
        ], className="filters"),
        html.Div(id="da-window-note", className="asof note-line"),
        dcc.Loading(html.Div(id="da-kpis", className="kpi-row kpi-row-4"), **LOADER),
        card("What changed", "Generated from the numbers below, every figure read from Exasol",
             dcc.Loading(html.Div(id="da-insights"), **LOADER)),
        card("Industry benchmark \u00b7 real CMS data",
             "How often US insurers deny claims: CMS Transparency in Coverage public use file "
             "(HealthCare.gov insurers, in-network claims). Context for the demo numbers, not a like-for-like "
             "comparison: insurer-side, all claim types.",
             dcc.Loading(html.Div(id="da-benchmark"), **LOADER),
             extra=html.Span("REAL DATA", className="pill pill-live")),
        html.Div([
            card("Root causes before vs after", "Denials per 1,000 adjudicated claims, by CARC category",
                 dcc.Loading(html.Div(id="da-dumbbell"), **LOADER)),
            card("Where denials come from", "Ranked by share of denials · click a row: category › CARC code › payer",
                 html.Div([dcc.Store(id="da-cause-path", data=[]),
                           dcc.Loading(html.Div(id="da-causes"), **LOADER)]),
                 extra=html.Div([
                     dcc.RadioItems(id="da-era", value="POST", inline=True, className="seg seg-sm",
                                    options=[{"label": "After", "value": "POST"}, {"label": "Before", "value": "PRE"}]),
                     dcc.RadioItems(id="da-measure", value="count", inline=True, className="seg seg-sm",
                                    options=[{"label": "Count", "value": "count"},
                                             {"label": "Denied $", "value": "amount"}]),
                 ], className="head-controls")),
        ], className="grid-2"),
        card("Breakdown", "Denial rate before vs after go-live",
             dcc.Loading(html.Div(id="da-breakdown"), **LOADER),
             extra=dcc.RadioItems(id="da-dim", value="payer", inline=True, className="seg seg-sm",
                                  options=[{"label": "Payer", "value": "payer"},
                                           {"label": "Specialty", "value": "specialty"},
                                           {"label": "Coder", "value": "coder"}])),
    ])


# ------------------------------------------------------------------------------------------
# Figures
# ------------------------------------------------------------------------------------------
def _dumbbell(items, fmt, height_per=44, unit="", vfmt=None, min_height=0):
    """items: [{label, pre, post, hover}] -> before (grey) vs after (blue) dumbbell on one shared axis, with a
    right-hand column 'before -> after  change' so the numbers never sit on top of the marks."""
    items = [i for i in items if i["pre"] is not None or i["post"] is not None]
    if not items:
        return message_fig("No adjudicated claims for this selection")
    vfmt = vfmt or (lambda v: f"{v:.1f}")
    items.sort(key=lambda i: num(i["pre"]))
    labels = [i["label"] for i in items]
    pre = [i["pre"] for i in items]
    post = [i["post"] for i in items]
    fig = base_fig(max(min_height, 78 + height_per * len(items)))
    for lab, a, b in zip(labels, pre, post):
        if a is not None and b is not None:
            fig.add_shape(type="line", x0=a, x1=b, y0=lab, y1=lab, line=dict(color="#cbd5e1", width=4), layer="below")
    fig.add_trace(go.Scatter(x=pre, y=labels, mode="markers", name="Before go-live",
                             marker=dict(size=12, color=PRE_COLOR, line=dict(color="#ffffff", width=2)),
                             customdata=[i["hover"] for i in items],
                             hovertemplate="<b>%{y}</b><br>Before: " + fmt[0] + "<br>%{customdata}<extra></extra>"))
    fig.add_trace(go.Scatter(x=post, y=labels, mode="markers", name="After go-live",
                             marker=dict(size=12, color=POST_COLOR, line=dict(color="#ffffff", width=2)),
                             customdata=[i["hover"] for i in items],
                             hovertemplate="<b>%{y}</b><br>After: " + fmt[1] + "<br>%{customdata}<extra></extra>"))
    # right-hand value column (text tokens; the change carries a status colour + arrow, never colour alone)
    fig.add_annotation(x=1.02, y=1.0, xref="paper", yref="paper", xanchor="left", yanchor="bottom", showarrow=False,
                       text="<b>before → after</b>", font=dict(size=11, color=INK2))
    for lab, a, b in zip(labels, pre, post):
        c = _chg(a, b) if a is not None and b is not None else None
        vals = f"{vfmt(a) if a is not None else '—'} → {vfmt(b) if b is not None else '—'}"
        if c is None:
            chg = ""
        else:
            arrow, col = ("▼", "#067647") if c < 0 else ("▲", "#b42318")
            chg = f"  <span style='color:{col}'><b>{arrow} {abs(c):.0%}</b></span>"
        fig.add_annotation(x=1.02, y=lab, xref="paper", yref="y", xanchor="left", showarrow=False,
                           text=f"<span style='color:#0f172a'>{vals}</span>{chg}", font=dict(size=12))
    hi = max(num(v) for v in pre + post if v is not None) or 1
    fig.update_layout(showlegend=True, legend=dict(orientation="h", x=0, y=1.02, yanchor="bottom",
                                                   font=dict(color=INK2, size=12)),
                      margin=dict(l=8, r=170, t=40, b=28))
    fig.update_xaxes(range=[0, hi * 1.08], showgrid=True, gridcolor="#eef2f6", ticksuffix=unit, tickformat=fmt[2])
    fig.update_yaxes(showgrid=False, tickfont=dict(color="#0f172a", size=12.5))
    return dcc.Graph(figure=fig, config={"displayModeBar": False})


def _causes(rows, measure, path):
    """Ranked drill-down list: category -> CARC -> payer. Bar length = share of the level's largest row;
    one hue (indigo) only - identity is carried by the text label, never by colour."""
    if not rows:
        return html.Div("No denials in this window.", className="card-sub")
    key = "DENIALS" if measure == "count" else "DENIED_AMT"
    fmt = (lambda x: f"{x:,.0f}") if measure == "count" else usd
    total = sum(num(r[key]) for r in rows) or 1
    level = len(path)
    if level == 0:
        sel, by, sub = rows, "CATEGORY", None
    elif level == 1:
        sel, by, sub = [r for r in rows if r["CATEGORY"] == path[0]], "CARC", "DESCRIPTION"
    else:
        sel, by, sub = [r for r in rows if r["CATEGORY"] == path[0] and r["CARC"] == path[1]], "PAYER", None
    groups = {}
    for r in sel:
        g = groups.setdefault(r[by], {"v": 0.0, "rec": 0.0, "sub": r.get(sub) if sub else None,
                                      "check": r["SHIELD_CHECK"]})
        g["v"] += num(r[key])
        g["rec"] += num(r["RECOVERED"])
    if not groups:
        return html.Div("Nothing left to show here.", className="card-sub")
    parent = sum(g["v"] for g in groups.values()) or 1
    top = max(g["v"] for g in groups.values()) or 1
    items = []
    for name, g in sorted(groups.items(), key=lambda kv: -kv[1]["v"]):
        meta = []
        if level == 1:
            meta.append(f"{g['sub']} · caught before submission by: {g['check']}")
        if level == 2:
            meta.append(f"{usd(g['rec'])} recovered on appeal")
        label = html.Div([html.Div(name, className="cause-name"),
                          html.Div(meta[0], className="cause-meta") if meta else None], className="cause-label")
        bar = html.Div(html.Div(className="cause-fill", style={"width": f"{max(g['v'] / top * 100, 1.5):.1f}%"}),
                       className="cause-track")
        val = html.Div([html.B(f"{g['v'] / total:.0%}"),
                        html.Span(f" {fmt(g['v'])}" + (" denials" if measure == "count" else ""),
                                  className="cause-meta")], className="cause-val")
        if level < 2:
            items.append(html.Button([label, bar, val, html.Span("›", className="cause-go")],
                                     id={"type": "da-cause-row", "key": name}, n_clicks=0, className="cause-row"))
        else:
            items.append(html.Div([label, bar, val, html.Span()], className="cause-row cause-leaf"))
    crumbs = [html.Button("All denials", id={"type": "da-cause-crumb", "depth": 0}, n_clicks=0,
                          className="crumb" + (" crumb-on" if level == 0 else ""))]
    for i, pth in enumerate(path, 1):
        crumbs += [html.Span("›", className="crumb-sep"),
                   html.Button(pth, id={"type": "da-cause-crumb", "depth": i}, n_clicks=0,
                               className="crumb" + (" crumb-on" if i == level else ""))]
    note = None
    if level:
        note = html.Div(f"{fmt(parent)}{' denials' if measure == 'count' else ''} · {parent / total:.0%} of all "
                        "denials in this window", className="card-sub cause-note")
    return html.Div([html.Div(crumbs, className="crumbs"), note, html.Div(items, className="cause-list")])


def _benchmark(k, dist, reasons, demo):
    stats = html.Div([
        html.Div([html.Div(f"{num(k['WEIGHTED_RATE']):.1%}", className="src-stat-v"),
                  html.Div("of in-network claims denied, all insurers", className="src-stat-k")], className="imp-stat"),
        html.Div([html.Div(f"{num(k['MEDIAN_RATE']):.1%}", className="src-stat-v"),
                  html.Div("median insurer", className="src-stat-k")], className="imp-stat"),
        html.Div([html.Div(f"{num(k['P25_RATE']):.0%}\u2013{num(k['P75_RATE']):.0%}", className="src-stat-v"),
                  html.Div("middle half of insurers", className="src-stat-k")], className="imp-stat"),
        html.Div([html.Div(f"{num(k['APPEAL_OVERTURN_RATE']):.0%}", className="src-stat-v"),
                  html.Div("of internal appeals overturned", className="src-stat-k")], className="imp-stat"),
        html.Div([html.Div(f"{num(k['CLAIMS']) / 1e6:,.0f}M", className="src-stat-v"),
                  html.Div(f"claims \u00b7 {int(num(k['INSURERS']))} insurers \u00b7 {int(num(k['DATA_YEAR']))}",
                           className="src-stat-k")], className="imp-stat"),
    ], className="imp-stats")
    # distribution of insurer denial rates, with the demo's synthetic rates marked
    f1 = base_fig(300)
    f1.add_trace(go.Bar(x=[num(r["BIN_PCT"]) + 1 for r in dist], y=[num(r["INSURERS"]) for r in dist],
                        width=1.7, marker=dict(color="#94a3b8", cornerradius=3), name="Insurers",
                        customdata=[[int(num(r["BIN_PCT"])), int(num(r["BIN_PCT"])) + 2, num(r["CLAIMS"]) / 1e6]
                                    for r in dist],
                        hovertemplate="%{customdata[0]}\u2013%{customdata[1]}% denied: <b>%{y}</b> insurers"
                                      "<br>%{customdata[2]:,.1f}M claims<extra></extra>"))
    # reference lines carry identity through a legend (not floating labels that collide when values are close)
    med = num(k["MEDIAN_RATE"])
    lines = [(med, f"Median insurer {med:.1%} (real)", "#0f172a", "dash")]
    for era, label, color, dash in (("PRE", "Demo before go-live", PRE_COLOR, "dot"),
                                    ("POST", "Demo after go-live", SERIES_1, "solid")):
        if demo.get(era) is not None:
            lines.append((demo[era], f"{label} {demo[era]:.1%} (synthetic)", color, dash))
    for v, label, color, dash in lines:
        f1.add_vline(x=v * 100, line=dict(color=color, width=2, dash=dash))
        f1.add_trace(go.Scatter(x=[None], y=[None], mode="lines", name=label,
                                line=dict(color=color, width=2, dash=dash), hoverinfo="skip"))
    f1.update_layout(showlegend=True, legend=dict(orientation="h", x=0, y=1.02, yanchor="bottom",
                                                  font=dict(size=11, color=INK2), traceorder="normal"))
    f1.data[0].showlegend = False
    f1.update_xaxes(title=dict(text="in-network claims denied (%)", font=dict(size=11, color=MUTED)), ticksuffix="%",
                    range=[0, max(num(r["BIN_PCT"]) for r in dist) + 4])
    f1.update_yaxes(title=dict(text="insurers", font=dict(size=11, color=MUTED)))
    f1.update_layout(margin=dict(l=8, r=16, t=46, b=8))
    # real reason mix
    rs = sorted(reasons, key=lambda r: num(r["SHARE"]))
    f2 = base_fig(300)
    f2.add_trace(go.Bar(x=[num(r["SHARE"]) for r in rs], y=[r["REASON"] for r in rs], orientation="h",
                        marker=dict(color=SERIES_1, cornerradius=3),
                        text=[f"{num(r['SHARE']):.0%}" for r in rs], textposition="outside", cliponaxis=False,
                        textfont=dict(color=INK2, size=11), customdata=[[num(r["DENIALS"]) / 1e6, r["CATEGORY"]] for r in rs],
                        hovertemplate="<b>%{y}</b><br>%{customdata[0]:,.1f}M denials \u00b7 %{x:.1%}<br>"
                                      "FirstPass category: %{customdata[1]}<extra></extra>"))
    f2.update_xaxes(visible=False, range=[0, max(num(r["SHARE"]) for r in rs) * 1.18])
    f2.update_yaxes(tickfont=dict(color="#0f172a", size=11.5))
    f2.update_layout(margin=dict(l=8, r=30, t=8, b=8), bargap=0.35)
    return html.Div([
        stats,
        html.Div([html.Div([html.Div("Insurers by denial rate", className="step-h"),
                            dcc.Graph(figure=f1, config={"displayModeBar": False})]),
                  html.Div([html.Div("Why insurers deny (share of denials with a reported reason)", className="step-h"),
                            dcc.Graph(figure=f2, config={"displayModeBar": False})])], className="grid-2"),
        html.P(["Source: ", html.A(k["SOURCE_DESC"], href="https://catalog.data.gov/dataset/transparency-in-coverage-puf-py2026",
                                   target="_blank"),
                ". Insurers with \u2265 1,000 in-network claims; suppressed cells excluded. CMS: denial rates are "
                "issuer-reported and not necessarily indicative of plan quality. Demo lines are FirstPass synthetic data."],
               className="card-sub"),
    ])


# ------------------------------------------------------------------------------------------
# Callbacks
# ------------------------------------------------------------------------------------------
def register(app, db):
    @app.callback(Output("da-benchmark", "children"), Input("da-window", "value"))
    def benchmark(_w):
        k = db.row(Q + "benchmark_kpis.sql")
        if db.has_error(k) or not k or k.get("WEIGHTED_RATE") is None:
            return html.P("Benchmark not loaded: run reference/load_benchmarks.py", className="empty")
        dist = db.rows(Q + "benchmark_dist.sql")
        reasons = db.rows(Q + "benchmark_reasons.sql")
        demo_rows = db.rows(Q + "demo_rates.sql", go_live=GO_LIVE)
        if db.has_error(dist) or db.has_error(reasons):
            return error_box((dist if db.has_error(dist) else reasons)[0]["_error"])
        demo = {} if db.has_error(demo_rows) else {r["ERA"]: num(r["RATE"]) for r in demo_rows}
        return _benchmark(k, dist, reasons, demo)

    has_error = db.has_error

    def q(path, **p):
        return db.rows(Q + path, go_live=GO_LIVE, **p)

    @app.callback(Output("da-payer", "options"), Input("da-window", "id"))
    def payers(_):
        rows = db.rows(Q + "filter_payers.sql")
        return [] if has_error(rows) else [{"label": r["OPT_LABEL"], "value": r["OPT_VALUE"]} for r in rows]

    @app.callback(Output("da-kpis", "children"), Output("da-window-note", "children"),
                  Output("da-dumbbell", "children"), Output("da-insights", "children"),
                  Input("da-payer", "value"), Input("da-window", "value"))
    def overview(payer, window):
        k = q("kpis.sql", window=window, payer=payer or "")
        cats = q("by_category.sql", window=window, payer=payer or "")
        payers_bd = q("breakdown.sql", window=window, payer=payer or "", dim="payer")
        for rows in (k, cats, payers_bd):
            if has_error(rows):
                err = error_box(rows[0]["_error"])
                return [err], "", err, err
        e = {r["ERA"]: r for r in k}
        if "PRE" not in e or "POST" not in e:
            msg = html.P("Not enough adjudicated claims on both sides of go-live for this selection.", className="card-sub")
            return [msg], "", msg, msg
        pre, post = e["PRE"], e["POST"]
        months = {x: max(num(e[x]["SPAN_DAYS"]) / 30.44, 0.5) for x in e}
        r_pre, r_post = num(pre["DENIED"]) / num(pre["CLAIMS"]), num(post["DENIED"]) / num(post["CLAIMS"])
        rec_pre = num(pre["RECOVERED"]) / num(pre["DENIED_AMT"]) if num(pre["DENIED_AMT"]) else None
        rec_post = num(post["RECOVERED"]) / num(post["DENIED_AMT"]) if num(post["DENIED_AMT"]) else None

        def arrow(a, b, lower_is_better=True, fmt=pct):
            if a is None or b is None:
                return None
            good = (b < a) == lower_is_better
            return html.Span(f"{'▼' if b < a else '▲'} from {fmt(a)}",
                             className="kpi-delta", style={"color": GOOD_TEXT if good else CRITICAL})

        cards = [
            kpi("Denial rate", pct(r_post), arrow(r_pre, r_post),
                f"{int(num(post['DENIED'])):,} of {int(num(post['CLAIMS'])):,} claims after go-live"),
            kpi("Denied charges per month", usd(num(post["DENIED_AMT"]) / months["POST"]),
                arrow(num(pre["DENIED_AMT"]) / months["PRE"], num(post["DENIED_AMT"]) / months["POST"], fmt=usd),
                f"{usd(post['DENIED_AMT'])} over {months['POST']:.1f} months"),
            kpi("Appeal recovery rate", pct(rec_post), arrow(rec_pre, rec_post, lower_is_better=False),
                f"{int(num(post['OPEN_APPEALS']))} appeals still open (post-period recovery understated)"),
            kpi("Written off per month", usd(num(post["WRITTEN_OFF"]) / months["POST"]),
                arrow(num(pre["WRITTEN_OFF"]) / months["PRE"], num(post["WRITTEN_OFF"]) / months["POST"], fmt=usd),
                "Denials never appealed (> 60 days)"),
        ]
        note = (f"Before: DOS {pre['FIRST_DOS']} → {pre['LAST_DOS']} ({int(num(pre['CLAIMS'])):,} adjudicated) "
                f"· After: {post['FIRST_DOS']} → {post['LAST_DOS']} ({int(num(post['CLAIMS'])):,}) "
                f"· go-live {GO_LIVE} · claims < 30 days old excluded"
                + (f" · payer {payer}" if payer else ""))

        # root causes per 1,000 claims
        by = {}
        for r in cats:
            by.setdefault(r["CATEGORY"], {"PRE": 0, "POST": 0, "carcs": set(), "amt": {"PRE": 0, "POST": 0}})
            by[r["CATEGORY"]][r["ERA"]] = num(r["DENIALS"])
            by[r["CATEGORY"]]["amt"][r["ERA"]] = num(r["DENIED_AMT"])
            by[r["CATEGORY"]]["carcs"].update(str(r["CARCS"]).split(", "))
        items = []
        for cat, d in by.items():
            a, b = _per_k(d["PRE"], pre["CLAIMS"]), _per_k(d["POST"], post["CLAIMS"])
            items.append({"label": cat, "pre": a, "post": b,
                          "hover": f"{', '.join(sorted(d['carcs']))} · {int(d['PRE'])} → {int(d['POST'])} "
                                   f"denials · {usd(d['amt']['PRE'])} → {usd(d['amt']['POST'])}"})
        dumbbell = [_dumbbell(items, ("%{x:.1f} per 1,000", "%{x:.1f} per 1,000", ".0f"), min_height=410),
                    html.P("Normalised per 1,000 adjudicated claims so windows of different volume compare fairly.",
                           className="card-sub")]

        # insights (every number from the queries above)
        bullets = [html.Li([html.B(f"Denial rate {pct(r_pre)} → {pct(r_post)} "
                                   f"({_chg(r_pre, r_post):+.0%})"),
                            f" on {int(num(pre['CLAIMS'])):,} vs {int(num(post['CLAIMS'])):,} adjudicated claims; "
                            f"≈ {max(r_pre - r_post, 0) * num(post['CLAIMS']):,.0f} denials avoided after go-live."])]
        movers = sorted(items, key=lambda i: num(i["post"]) - num(i["pre"]))
        if movers and movers[0]["pre"]:
            m = movers[0]
            bullets.append(html.Li([html.B(f"{m['label']} improved most:"),
                                    f" {num(m['pre']):.1f} → {num(m['post']):.1f} denials per 1,000 claims "
                                    f"({_chg(m['pre'], num(m['post'])):+.0%})."]))
        top_post = max(items, key=lambda i: num(i["post"]), default=None)
        if top_post:
            share = num(top_post["post"]) / max(sum(num(i["post"]) for i in items), 1e-9)
            bullets.append(html.Li([html.B(f"Biggest remaining driver: {top_post['label']}"),
                                    f" ({num(top_post['post']):.1f} per 1,000, {share:.0%} of denials after go-live). "
                                    "Denials here are hardest to predict before submission; target documentation."]))
        pb = [r for r in payers_bd if num(r["POST_CLAIMS"]) >= 30 and num(r["PRE_CLAIMS"]) >= 30]
        if pb and not payer:
            worst = max(pb, key=lambda r: num(r["POST_DENIED"]) / num(r["POST_CLAIMS"]))
            w_pre = num(worst["PRE_DENIED"]) / num(worst["PRE_CLAIMS"])
            w_post = num(worst["POST_DENIED"]) / num(worst["POST_CLAIMS"])
            bullets.append(html.Li([html.B(f"{worst['DIM_KEY']} is still the highest-denial payer"),
                                    f" at {pct(w_post)} (was {pct(w_pre)}). Review its payer rules and thresholds."]))
        return cards, note, dumbbell, html.Ul(bullets, className="insights")

    @app.callback(Output("da-cause-path", "data"),
                  Input({"type": "da-cause-row", "key": ALL}, "n_clicks"),
                  Input({"type": "da-cause-crumb", "depth": ALL}, "n_clicks"),
                  Input("da-payer", "value"), Input("da-window", "value"), Input("da-era", "value"),
                  State("da-cause-path", "data"), prevent_initial_call=True)
    def cause_path(_rows, _crumbs, _payer, _window, _era, path):
        trig = ctx.triggered_id
        path = path or []
        if isinstance(trig, dict):
            if not (ctx.triggered and ctx.triggered[0].get("value")):
                return no_update
            if trig["type"] == "da-cause-row":
                return (path + [trig["key"]])[:2]
            return path[:trig["depth"]]
        return []                                           # filter changed: back to the top level

    @app.callback(Output("da-causes", "children"), Input("da-payer", "value"), Input("da-window", "value"),
                  Input("da-era", "value"), Input("da-measure", "value"), Input("da-cause-path", "data"))
    def causes(payer, window, era, measure, path):
        rows = q("treemap.sql", window=window, payer=payer or "", era=era)
        if has_error(rows):
            return error_box("Query failed: " + str(rows[0]["_error"])[:140])
        return _causes(rows, measure, path or [])

    @app.callback(Output("da-breakdown", "children"), Input("da-payer", "value"), Input("da-window", "value"),
                  Input("da-dim", "value"))
    def breakdown(payer, window, dim):
        rows = q("breakdown.sql", window=window, payer=payer or "", dim=dim)
        if has_error(rows):
            return error_box(rows[0]["_error"])
        if dim in ("payer", "specialty"):
            items = []
            for r in rows:
                a = num(r["PRE_DENIED"]) / num(r["PRE_CLAIMS"]) if num(r["PRE_CLAIMS"]) else None
                b = num(r["POST_DENIED"]) / num(r["POST_CLAIMS"]) if num(r["POST_CLAIMS"]) else None
                items.append({"label": r["DIM_KEY"], "pre": a, "post": b,
                              "hover": f"{int(num(r['PRE_DENIED']))}/{int(num(r['PRE_CLAIMS']))} → "
                                       f"{int(num(r['POST_DENIED']))}/{int(num(r['POST_CLAIMS']))} claims denied · "
                                       f"{usd(r['POST_DENIED_AMT'])} denied after"})
            return _dumbbell(items, ("%{x:.1%}", "%{x:.1%}", ".0%"), height_per=40, vfmt=lambda v: f"{v:.1%}")
        data = []
        for r in rows:
            a = num(r["PRE_DENIED"]) / num(r["PRE_CLAIMS"]) if num(r["PRE_CLAIMS"]) else None
            b = num(r["POST_DENIED"]) / num(r["POST_CLAIMS"]) if num(r["POST_CLAIMS"]) else None
            data.append({"CODER": r["DIM_KEY"], "PROFILE": r["EXTRA"], "PRE_RATE": a, "POST_RATE": b,
                         "CHANGE_PP": None if a is None or b is None else (b - a) * 100,
                         "POST_CLAIMS": int(num(r["POST_CLAIMS"])), "POST_DENIED": int(num(r["POST_DENIED"])),
                         "POST_DENIED_AMT": num(r["POST_DENIED_AMT"])})
        pctf = {"function": "params.value == null ? '—' : d3.format('.1%')(params.value)"}
        return [dag.AgGrid(
            rowData=data, className="ag-theme-quartz", style={"height": "460px", "width": "100%"},
            columnDefs=[
                {"field": "CODER", "headerName": "Coder", "width": 110, "cellClass": "mono", "pinned": "left"},
                {"field": "PROFILE", "headerName": "Credential · experience · audit errors", "flex": 1,
                 "minWidth": 260},
                {"field": "PRE_RATE", "headerName": "Before", "width": 100, "type": "rightAligned",
                 "valueFormatter": pctf},
                {"field": "POST_RATE", "headerName": "After", "width": 100, "type": "rightAligned",
                 "valueFormatter": pctf, "sort": "desc"},
                {"field": "CHANGE_PP", "headerName": "Change (pp)", "width": 120, "type": "rightAligned",
                 "valueFormatter": {"function": "params.value == null ? '—' : d3.format('+.1f')(params.value)"},
                 "cellClassRules": {"delta-good": "params.value < 0", "delta-bad": "params.value > 0"}},
                {"field": "POST_CLAIMS", "headerName": "Claims after", "width": 120, "type": "rightAligned"},
                {"field": "POST_DENIED_AMT", "headerName": "Denied $ after", "width": 130, "type": "rightAligned",
                 "valueFormatter": {"function": "d3.format('$,.0f')(params.value)"}},
            ],
            defaultColDef={"sortable": True, "resizable": True, "filter": True},
        ), html.P("Coders shown by ID only (aggregate view). Rates on small volumes are noisy: check claim counts.",
                  className="card-sub")]

"""
Screen 4 - Denial Analytics (Billing Manager + CFO; aggregate only - no claim rows, no PHI).

Before vs after the Claims Shield go-live, by date of service. Default comparison uses MATCHED
windows (same length either side of go-live) so volumes and dollars are comparable; rates are
normalised per 1,000 adjudicated claims. Claims < 30 days old are excluded (not yet adjudicated).
"""
import dash_ag_grid as dag
import plotly.graph_objects as go
from dash import Input, Output, dcc, html

from ui import (GOOD_TEXT, CRITICAL, INK2, SERIES_1, base_fig, card, error_box, kpi, message_fig, num,
                pct, usd)

Q = "queries/denial_analytics/"
GO_LIVE = "2026-05-31"
PRE_COLOR, POST_COLOR = "#a9a8a2", SERIES_1
# Treemap uses ONE hue: tiles carry identity through direct labels + 2px gaps; area carries size.
# (6 categorical hues fail the all-pairs CVD/normal-vision check for adjacent treemap tiles -
#  validated with the dataviz palette validator - so category is never encoded by colour alone.)
TILE, TILE_TEXT = SERIES_1, "#ffffff"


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
        dcc.Loading(html.Div(id="da-kpis", className="kpi-row kpi-row-4"), type="dot", color=SERIES_1),
        card("What changed", "Generated from the numbers below, every figure read from Exasol",
             dcc.Loading(html.Div(id="da-insights"), type="dot", color=SERIES_1)),
        html.Div([
            card("Root causes before vs after", "Denials per 1,000 adjudicated claims, by CARC category",
                 dcc.Loading(html.Div(id="da-dumbbell"), type="dot", color=SERIES_1)),
            card("Root-cause map", "Category › CARC › payer · click to drill in",
                 dcc.Loading(dcc.Graph(id="da-treemap", config={"displayModeBar": False}), type="dot",
                             color=SERIES_1),
                 extra=html.Div([
                     dcc.RadioItems(id="da-era", value="POST", inline=True, className="seg seg-sm",
                                    options=[{"label": "After", "value": "POST"}, {"label": "Before", "value": "PRE"}]),
                     dcc.RadioItems(id="da-measure", value="count", inline=True, className="seg seg-sm",
                                    options=[{"label": "Count", "value": "count"},
                                             {"label": "Denied $", "value": "amount"}]),
                 ], className="head-controls")),
        ], className="grid-2"),
        card("Breakdown", "Denial rate before vs after go-live",
             dcc.Loading(html.Div(id="da-breakdown"), type="dot", color=SERIES_1),
             extra=dcc.RadioItems(id="da-dim", value="payer", inline=True, className="seg seg-sm",
                                  options=[{"label": "Payer", "value": "payer"},
                                           {"label": "Specialty", "value": "specialty"},
                                           {"label": "Coder", "value": "coder"}])),
    ])


# ------------------------------------------------------------------------------------------
# Figures
# ------------------------------------------------------------------------------------------
def _dumbbell(items, fmt, height_per=34, unit=""):
    """items: [{label, pre, post, hover}] -> before (grey) vs after (blue) dumbbell, one shared axis."""
    items = [i for i in items if i["pre"] is not None or i["post"] is not None]
    if not items:
        return message_fig("No adjudicated claims for this selection")
    items.sort(key=lambda i: num(i["pre"]))
    labels = [i["label"] for i in items]
    pre = [i["pre"] for i in items]
    post = [i["post"] for i in items]
    fig = base_fig(70 + height_per * len(items))
    for lab, a, b in zip(labels, pre, post):
        if a is not None and b is not None:
            fig.add_shape(type="line", x0=a, x1=b, y0=lab, y1=lab, line=dict(color="#d9d8d2", width=3), layer="below")
    fig.add_trace(go.Scatter(x=pre, y=labels, mode="markers", name="Before go-live",
                             marker=dict(size=11, color=PRE_COLOR, line=dict(color="#fcfcfb", width=2)),
                             customdata=[i["hover"] for i in items],
                             hovertemplate="<b>%{y}</b><br>Before: " + fmt[0] + "<br>%{customdata}<extra></extra>"))
    texts = []
    for a, b in zip(pre, post):
        c = _chg(a, b) if a is not None and b is not None else None
        texts.append("" if c is None else f"{c:+.0%}")
    fig.add_trace(go.Scatter(x=post, y=labels, mode="markers+text", name="After go-live", text=texts,
                             textposition="middle right", textfont=dict(color=INK2, size=11),
                             marker=dict(size=11, color=POST_COLOR, line=dict(color="#fcfcfb", width=2)),
                             customdata=[i["hover"] for i in items],
                             hovertemplate="<b>%{y}</b><br>After: " + fmt[1] + "<br>%{customdata}<extra></extra>"))
    hi = max(num(v) for v in pre + post if v is not None) or 1
    fig.update_layout(showlegend=True, legend=dict(orientation="h", x=0, y=1.02, yanchor="bottom",
                                                   font=dict(color=INK2, size=12)),
                      margin=dict(l=8, r=40, t=36, b=24))
    fig.update_xaxes(range=[0, hi * 1.18], showgrid=True, gridcolor="#eeede8", ticksuffix=unit,
                     tickformat=fmt[2])
    fig.update_yaxes(showgrid=False, tickfont=dict(color=INK2))
    return dcc.Graph(figure=fig, config={"displayModeBar": False})


def _treemap(rows, measure):
    if not rows:
        return message_fig("No denials in this window", 440)
    key = "DENIALS" if measure == "count" else "DENIED_AMT"
    ids, labels, parents, values, hover = ["root"], ["All denials"], [""], [0], [""]
    cats, carcs = {}, {}
    for r in rows:
        v = num(r[key])
        cats[r["CATEGORY"]] = cats.get(r["CATEGORY"], 0) + v
        ck = (r["CATEGORY"], r["CARC"])
        carcs.setdefault(ck, {"v": 0, "desc": r["DESCRIPTION"], "check": r["SHIELD_CHECK"]})["v"] += v
    fmt = (lambda x: f"{x:,.0f} denials") if measure == "count" else usd
    for cat, v in cats.items():
        ids.append(f"c/{cat}"), labels.append(cat), parents.append("root"), values.append(v)
        hover.append(fmt(v))
    for (cat, carc), info in carcs.items():
        ids.append(f"k/{cat}/{carc}"), labels.append(carc), parents.append(f"c/{cat}"), values.append(info["v"])
        hover.append(f"{fmt(info['v'])}<br>{info['desc']}<br>Caught pre-submit by: {info['check']}")
    for r in rows:
        ids.append(f"p/{r['CATEGORY']}/{r['CARC']}/{r['PAYER']}"), labels.append(r["PAYER"])
        parents.append(f"k/{r['CATEGORY']}/{r['CARC']}"), values.append(num(r[key]))
        hover.append(f"{fmt(num(r[key]))} · {usd(r['RECOVERED'])} recovered on appeal")
    values[0] = sum(cats.values())
    fig = base_fig(440)
    fig.add_trace(go.Treemap(
        ids=ids, labels=labels, parents=parents, values=values, branchvalues="total",
        marker=dict(colors=["#fcfcfb"] + [TILE] * (len(ids) - 1), line=dict(color="#fcfcfb", width=2)),
        maxdepth=2, insidetextfont=dict(color=TILE_TEXT, size=13), textinfo="label+value+percent root",
        texttemplate="%{label}<br>%{percentRoot:.0%}", customdata=hover,
        hovertemplate="<b>%{label}</b><br>%{customdata}<br>%{percentRoot:.1%} of all denials<extra></extra>",
        root=dict(color="#fcfcfb"), pathbar=dict(visible=True, textfont=dict(color=INK2)),
    ))
    fig.update_layout(margin=dict(l=0, r=0, t=28, b=0))
    return fig


# ------------------------------------------------------------------------------------------
# Callbacks
# ------------------------------------------------------------------------------------------
def register(app, db):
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
        dumbbell = [_dumbbell(items, ("%{x:.1f} per 1,000", "%{x:.1f} per 1,000", ".0f")),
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

    @app.callback(Output("da-treemap", "figure"), Input("da-payer", "value"), Input("da-window", "value"),
                  Input("da-era", "value"), Input("da-measure", "value"))
    def treemap(payer, window, era, measure):
        rows = q("treemap.sql", window=window, payer=payer or "", era=era)
        if has_error(rows):
            return message_fig("Query failed: " + str(rows[0]["_error"])[:140], 440)
        return _treemap(rows, measure)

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
            return _dumbbell(items, ("%{x:.1%}", "%{x:.1%}", ".0%"))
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
                 "cellClassRules": {"delta-good": "x < 0", "delta-bad": "x > 0"}},
                {"field": "POST_CLAIMS", "headerName": "Claims after", "width": 120, "type": "rightAligned"},
                {"field": "POST_DENIED_AMT", "headerName": "Denied $ after", "width": 130, "type": "rightAligned",
                 "valueFormatter": {"function": "d3.format('$,.0f')(params.value)"}},
            ],
            defaultColDef={"sortable": True, "resizable": True, "filter": True},
        ), html.P("Coders shown by ID only (aggregate view). Rates on small volumes are noisy: check claim counts.",
                  className="card-sub")]

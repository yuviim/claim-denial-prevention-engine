"""Screen 1 - Command Center: KPIs, denial trend, CARC reasons, payer comparison, fix-first list."""
from dash import Input, Output, dcc, html

from ui import (LOADER, BAND, DE_EMPHASIS, GOOD_TEXT, CRITICAL, INK, INK2, MUTED, PERSONAS, SERIES_1, STATUS,
                SURFACE, base_fig, card, delta, error_box, error_fig, kpi, message_fig, num, pct, rate,
                risk_badge, scope_coder, status_chip, usd)
import plotly.graph_objects as go

GO_LIVE = "2026-05-31"          # Claims Shield go-live (= model train/test split, models/v1 manifest)
TARGET_RATE = 0.04              # programme target: denial rate under 4%
INDUSTRY_BAND = (0.08, 0.10)    # industry average initial denial rate 8-10%
PERIODS = [(30, "30 days"), (90, "90 days"), (180, "180 days"), (365, "12 months")]
Q = "queries/command_center/"


def _has_error(rows):
    return isinstance(rows, (list, dict)) and bool(rows) and "_error" in (rows[0] if isinstance(rows, list) else rows)


def layout(params=None):
    period_opts = [{"label": l, "value": d} for d, l in PERIODS]
    return html.Div([
        html.Div([
            html.Div([html.Label("Period", htmlFor="cc-period"),
                      dcc.RadioItems(id="cc-period", options=period_opts, value=90, inline=True,
                                     className="seg")], className="filter"),
            html.Div([html.Label("Payer", htmlFor="cc-payer"),
                      dcc.Dropdown(id="cc-payer", options=[], value=None, placeholder="All payers",
                                   clearable=True, className="dd")], className="filter filter-payer"),
            html.Button("↻ Refresh", id="cc-refresh", n_clicks=0, className="btn"),
        ], className="filters"),
        dcc.Loading(html.Div(id="cc-kpis", className="kpi-row"), **LOADER),
        html.Div([
            card("Denial rate trend", "Monthly, by date of service · adjudicated claims",
                  dcc.Loading(dcc.Graph(id="cc-trend", config={"displayModeBar": False}), **LOADER)),
        ], className="grid-1"),
        html.Div([
            card("Top denial reasons", "CARC codes in the selected period",
                  dcc.Loading(dcc.Graph(id="cc-carc", config={"displayModeBar": False}), **LOADER),
                  extra=dcc.RadioItems(id="cc-carc-metric", options=[{"label": "Count", "value": "count"},
                                                                     {"label": "Denied $", "value": "amount"}],
                                       value="count", inline=True, className="seg seg-sm")),
            card("Denial rate by payer", "Selected period · dashed line = 4% target",
                  dcc.Loading(dcc.Graph(id="cc-payers", config={"displayModeBar": False}), **LOADER)),
        ], className="grid-2"),
        card("Pre-submit queue — fix first",
              "Scored inside Exasol by the PYSHIELD UDFs · ordered by risk × billed amount",
              dcc.Loading(html.Div(id="cc-queue"), **LOADER)),
    ])


def _trend_figure(rows):
    if _has_error(rows):
        return error_fig(rows, 340)
    if not rows:
        return message_fig("No adjudicated claims for this selection", 340)
    x = [r["MONTH_START"] for r in rows]
    y = [num(r["DENIAL_RATE"]) for r in rows]
    fig = base_fig(340)
    top = max(0.13, max(y) * 1.15)
    fig.add_hrect(y0=INDUSTRY_BAND[0], y1=INDUSTRY_BAND[1], fillcolor=BAND, line_width=0, layer="below")
    fig.add_annotation(x=x[0], y=INDUSTRY_BAND[1], text="Industry avg 8–10%", showarrow=False,
                       xanchor="left", yanchor="bottom", font=dict(color=MUTED, size=11))
    fig.add_hline(y=TARGET_RATE, line=dict(color=MUTED, width=1, dash="dot"), layer="below")
    fig.add_annotation(x=x[0], y=TARGET_RATE, text="Target < 4%", showarrow=False, xanchor="left",
                       yanchor="bottom", font=dict(color=MUTED, size=11))
    fig.add_shape(type="line", x0=GO_LIVE, x1=GO_LIVE, y0=0, y1=1, yref="paper",
                  line=dict(color=INK2, width=1, dash="dash"))
    fig.add_annotation(x=GO_LIVE, y=1, yref="paper", text="FirstPass go-live", showarrow=False,
                       xanchor="left", yanchor="top", xshift=6, font=dict(color=INK2, size=11))
    fig.add_trace(go.Scatter(
        x=x, y=y, mode="lines+markers", line=dict(color=SERIES_1, width=2),
        marker=dict(size=8, color=SERIES_1, line=dict(color=SURFACE, width=2)),
        customdata=[[int(num(r["DENIED"])), int(num(r["CLAIMS"]))] for r in rows],
        hovertemplate="%{x|%b %Y}<br><b>%{y:.1%}</b> denial rate<br>"
                      "%{customdata[0]:,} denied of %{customdata[1]:,} claims<extra></extra>",
    ))
    fig.add_annotation(x=x[-1], y=y[-1], text=f"<b>{pct(y[-1])}</b>", showarrow=False, xanchor="left",
                       xshift=8, font=dict(color=INK, size=12))
    fig.update_yaxes(tickformat=".0%", range=[0, top])
    fig.update_xaxes(dtick="M2", tickformat="%b %Y")
    return fig


def _carc_figure(rows, metric):
    if _has_error(rows):
        return error_fig(rows)
    if not rows:
        return message_fig("No denials in this period")
    key = "DENIALS" if metric == "count" else "DENIED_AMT"
    rows = sorted(rows, key=lambda r: num(r[key]))
    vals = [num(r[key]) for r in rows]
    labels = [f"{r['CARC']}  {r['CATEGORY']}" for r in rows]
    text = [f"{int(v):,}" if metric == "count" else usd(v) for v in vals]
    fig = base_fig(max(260, 40 * len(rows) + 40))
    fig.add_trace(go.Bar(
        x=vals, y=labels, orientation="h", marker=dict(color=SERIES_1, cornerradius=4),
        text=text, textposition="outside", cliponaxis=False, textfont=dict(color=INK2),
        customdata=[[r["DESCRIPTION"], int(num(r["DENIALS"])), usd(r["DENIED_AMT"]), usd(r["RECOVERED_AMT"]),
                     num(r["SHARE"])] for r in rows],
        hovertemplate="<b>%{y}</b><br>%{customdata[0]}<br>%{customdata[1]:,} denials "
                      "(%{customdata[4]:.0%}) · %{customdata[2]} denied<br>"
                      "%{customdata[3]} recovered on appeal<extra></extra>",
    ))
    fig.update_xaxes(visible=False, range=[0, max(vals) * 1.22])
    fig.update_yaxes(showgrid=False, tickfont=dict(color=INK2))
    fig.update_layout(bargap=0.35)
    return fig


def _payer_figure(rows, selected):
    if _has_error(rows):
        return error_fig(rows)
    rows = [r for r in rows if r["DENIAL_RATE"] is not None]
    if not rows:
        return message_fig("No adjudicated claims in this period")
    rows = sorted(rows, key=lambda r: num(r["DENIAL_RATE"]))
    rates = [num(r["DENIAL_RATE"]) for r in rows]
    colors = [SERIES_1 if (not selected or r["PAYER_ID"] == selected) else DE_EMPHASIS for r in rows]
    fig = base_fig(max(260, 32 * len(rows) + 40))
    fig.add_vline(x=TARGET_RATE, line=dict(color=MUTED, width=1, dash="dot"), layer="below")
    fig.add_trace(go.Bar(
        x=rates, y=[r["PAYER_NAME"] for r in rows], orientation="h",
        marker=dict(color=colors, cornerradius=4), text=[pct(v) for v in rates], textposition="outside",
        cliponaxis=False, textfont=dict(color=INK2),
        customdata=[[int(num(r["DENIED"])), int(num(r["CLAIMS"])), pct(r["PRIOR_RATE"])] for r in rows],
        hovertemplate="<b>%{y}</b><br>%{x:.1%} denial rate<br>%{customdata[0]:,} denied of "
                      "%{customdata[1]:,}<br>Prior period: %{customdata[2]}<extra></extra>",
    ))
    fig.update_xaxes(visible=False, range=[0, max(max(rates), TARGET_RATE) * 1.25])
    fig.update_yaxes(showgrid=False, tickfont=dict(color=INK2))
    fig.update_layout(bargap=0.35)
    return fig


def _queue_section(mix, top, claim_level, base=""):
    if _has_error(mix):
        return error_box(mix[0]["_error"])
    by = {r["REC_ACTION"]: r for r in mix}
    total = sum(int(num(r["CLAIMS"])) for r in mix) or 1
    tiles = []
    for action in ("BLOCK", "REVIEW", "AUTO_SUBMIT"):
        r, s = by.get(action, {}), STATUS[action]
        n = int(num(r.get("CLAIMS")))
        tiles.append(dcc.Link([
            html.Div([html.Span(s["icon"], className="tile-icon", style={"color": s["color"]},
                                **{"aria-hidden": "true"}), html.Span(s["label"], className="tile-label")]),
            html.Div(f"{n:,}", className="tile-value"),
            html.Div(f"{n / total:.0%} of queue · {usd(r.get('BILLED_AMT'))} billed", className="tile-detail"),
            html.Div(s["hint"], className="tile-hint"),
            html.Div("Open in queue", className="tile-cta"),
        ], href=f"{base}queue?route={action}", className="tile tile-click",
           title=f"Open the Pre-Submit Queue filtered to {s['label']}"))
    children = [html.Div(tiles, className="tiles")]
    if not claim_level:
        children.append(html.P("Claim-level worklist hidden in the CFO view (aggregate data only).",
                               className="card-sub note"))
        return children
    if _has_error(top):
        children.append(error_box(top[0]["_error"]))
        return children
    if not top:
        children.append(html.P("Nothing to fix — every pending claim in this selection is clean.",
                               className="card-sub note"))
        return children
    head = html.Thead(html.Tr([html.Th(h) for h in
                               ("Claim", "Payer", "CPT / ICD-10", "Billed", "Risk", "Action", "Top risk factor",
                                "Filing days left")]))
    body = []
    for r in top:
        days = r.get("FILING_DAYS_LEFT")
        days = None if days is None else int(num(days))
        factor = r.get("TOP_FACTOR") or (r.get("OVERRIDE_REASON") or "—")
        body.append(html.Tr([
            html.Td(dcc.Link(r["CLAIM_ID"], href=f"{base}claim-detail?claim={r['CLAIM_ID']}"), className="mono"),
            html.Td(r["PAYER"]),
            html.Td(f"{r['CPT']}{('-' + r['MODIFIER']) if r.get('MODIFIER') else ''} / {r['ICD']}", className="mono"),
            html.Td(usd(r["AMOUNT"]), className="num"),
            html.Td(risk_badge(r["RISK_SCORE"])),
            html.Td(status_chip(r["REC_ACTION"])),
            html.Td([html.Div(factor), html.Div(r.get("TOP_FIX") or r.get("OVERRIDE_REASON") or "",
                                                className="fix")]),
            html.Td("—" if days is None else
                    html.Span(f"{days}" if days >= 0 else f"{abs(days)} over",
                              className="num " + ("late" if days < 15 else ""))),
        ]))
    children.append(html.Div(html.Table([head, html.Tbody(body)], className="worklist"), className="table-wrap"))
    return children


def register(app, db):
    """Callbacks for this screen. db.rows / db.row run SQL files through the bound Exasol profile."""
    has_error = db.has_error

    def rows(path, **params):
        return db.rows(Q + path, **params)

    def row(path, **params):
        return db.row(Q + path, **params)

    @app.callback(Output("cc-payer", "options"), Input("cc-period", "id"))
    def load_payers(_):
        payers = rows("filter_payers.sql")
        if has_error(payers):
            return []
        return [{"label": r["OPT_LABEL"], "value": r["OPT_VALUE"]} for r in payers]

    common = [Input("cc-period", "value"), Input("cc-payer", "value"), Input("persona", "value"),
              Input("coder", "value"), Input("cc-refresh", "n_clicks")]

    # ---------------- KPI row ----------------
    @app.callback(Output("cc-kpis", "children"), Output("asof", "children"), *common)
    def kpis(days, payer, persona, coder, _n):
        coder_id = scope_coder(persona, coder)
        k = row("kpis.sql", days=int(days), payer=payer or "", coder=coder_id, go_live=GO_LIVE)
        o = row("ops_kpis.sql", days=int(days), payer=payer or "", coder=coder_id)
        if has_error(k) or has_error(o):
            err = (k if has_error(k) else o)["_error"]
            return [error_box(err)], ""
        period = dict(PERIODS)[int(days)]
        cur_rate = rate(k["DENIED_CUR"], k["CLAIMS_CUR"])
        prior_rate = rate(k["DENIED_PRIOR"], k["CLAIMS_PRIOR"])
        pre_rate = rate(k["PRE_DENIED"], k["PRE_CLAIMS"])
        post_rate = rate(k["POST_DENIED"], k["POST_CLAIMS"])
        impact = None
        if pre_rate is not None and post_rate is not None:
            lift = max(pre_rate - post_rate, 0.0)
            impact = (lift * num(k["POST_CLAIMS"]), lift * num(k["POST_BILLED"]))
        on_target = cur_rate is not None and cur_rate < TARGET_RATE
        cards = [
            kpi(f"Denial rate · last {period}", pct(cur_rate),
                 delta(cur_rate, prior_rate, label=f"vs prior {period}"),
                 html.Span([("✓ " if on_target else "✗ ") + ("on target" if on_target else "above target"),
                            f" (< {TARGET_RATE:.0%}) · {int(num(k['CLAIMS_CUR'])):,} claims adjudicated"],
                           style={"color": GOOD_TEXT if on_target else CRITICAL} if cur_rate is not None else None)),
            kpi(f"Denied charges · last {period}", usd(k["DENIED_AMT_CUR"]),
                 delta(num(k["DENIED_AMT_CUR"]), num(k["DENIED_AMT_PRIOR"]) or None, unit="rel",
                        label=f"vs prior {period}"),
                 f"{int(num(k['DENIED_CUR'])):,} denied claims"),
            kpi("Denial rate: before vs with FirstPass",
                 f"{pct(pre_rate)} → {pct(post_rate)}",
                 f"Before vs after FirstPass started ({GO_LIVE})",
                 (f"≈ {impact[0]:,.0f} denials avoided · {usd(impact[1])} charges"
                  if impact else None)),
            kpi("Claims to fix before sending", f"{int(num(o['AT_RISK_CLAIMS'])):,}",
                 f"of {int(num(o['PENDING_CLAIMS'])):,} pending claims · {usd(o['AT_RISK_AMT'])} billed",
                 f"{STATUS['BLOCK']['icon']} {int(num(o['BLOCKED_CLAIMS'])):,} blocked until fixed"),
            kpi("Denied claims being appealed", f"{int(num(o['OPEN_APPEALS'])):,}",
                 f"{usd(o['OPEN_APPEAL_AMT'])} under appeal · {int(num(o['DUE_14D']))} deadline ≤ 14 days",
                 f"{usd(o['RECOVERED_AMT'])} recovered in last {period}"),
        ]
        scope = f"Coder {coder_id} · " if coder_id else ""
        scope += f"{payer} · " if payer else ""
        return cards, f"{scope}Data as of {k['AS_OF']} · live from Exasol"

    # ---------------- charts ----------------
    @app.callback(Output("cc-trend", "figure"), Input("cc-payer", "value"), Input("persona", "value"),
                  Input("coder", "value"), Input("cc-refresh", "n_clicks"))
    def trend(payer, persona, coder, _n):
        return _trend_figure(rows("trend.sql", payer=payer or "", coder=scope_coder(persona, coder)))

    @app.callback(Output("cc-carc", "figure"), Input("cc-carc-metric", "value"), *common)
    def carc(metric, days, payer, persona, coder, _n):
        return _carc_figure(rows("carc.sql", days=int(days), payer=payer or "", coder=scope_coder(persona, coder)), metric)

    @app.callback(Output("cc-payers", "figure"), *common)
    def payers(days, payer, persona, coder, _n):
        return _payer_figure(rows("payers.sql", days=int(days), coder=scope_coder(persona, coder)), payer)

    @app.callback(Output("cc-queue", "children"), Input("cc-payer", "value"), Input("persona", "value"),
                  Input("coder", "value"), Input("cc-refresh", "n_clicks"))
    def queue(payer, persona, coder, _n):
        scope = dict(payer=payer or "", coder=scope_coder(persona, coder))
        claim_level = PERSONAS.get(persona, PERSONAS["billing_manager"])["claim_level"]
        mix = rows("queue_mix.sql", **scope)
        top = rows("queue_top.sql", **scope) if claim_level else []
        return _queue_section(mix, top, claim_level, db.base)


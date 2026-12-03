"""
Screen 6 - Ask Shield: natural-language questions answered through the Exasol MCP server.

Free-form questions: Claude (claude-opus-5-5) explores the schema and writes SQL via MCP tools.
Example questions go straight to the MCP server (no API key needed).
Answers show the result, chart and summary; the SQL is not shown on screen but is kept in the activity log.
All SQL runs as CLAIMS_SHIELD_ASK:
read-only and without PHI tables, enforced by Exasol + the MCP server.
"""
import re
import time

import dash_ag_grid as dag
import plotly.graph_objects as go
from dash import ALL, Input, Output, State, ctx, dcc, html, no_update

import askshield
import letters
from ask_examples import EXAMPLES
from ui import INK2, PERSONAS, SERIES_1, base_fig, error_box, num, LOADER

MAX_HISTORY = 6


def layout(params=None):
    return html.Div([
        dcc.Store(id="ask-history", data=[], storage_type="memory"),
        html.Div(id="ask-status", className="ask-status"),
        html.Section([
            html.Label("Ask about claims, denials, appeals, the EHR, streaming, rules, alerts or logs", htmlFor="ask-q",
                       className="ask-label"),
            html.Div([
                dcc.Textarea(id="ask-q", className="textarea ask-input",
                             placeholder="e.g. Which payers deny knee MRIs most often since go-live, and why?"),
                html.Button("Ask →", id="ask-go", n_clicks=0, className="btn btn-primary ask-btn"),
            ], className="ask-row"),
            html.Div([html.Span("Try:", className="card-sub")] + [
                html.Button(ex["q"], id={"type": "ask-ex", "index": i}, n_clicks=0, className="chip-btn")
                for i, ex in enumerate(EXAMPLES)], className="examples"),
        ], className="card"),
        dcc.Loading(html.Div(id="ask-result"), **LOADER),
        html.Div(id="ask-history-view"),
    ])


# ------------------------------------------------------------------------------------------
# Rendering
# ------------------------------------------------------------------------------------------
def _match(cols, name):
    name = (name or "").upper()
    return next((c for c in cols if c.upper() == name), None)


NUMBER = re.compile(r"^-?\d+(\.\d+)?$")   # "2024-11" is a month, not a number
MONEY_HINTS = ("DOLLAR", "AMOUNT", "AMT", "BILLED", "CHARGE", "PAID", "RECOVER", "DENIED_USD", "COST", "_USD")
PCT_HINTS = ("PCT", "PERCENT", "RATE")


def _is_money(col):
    c = col.upper()
    return any(h in c for h in MONEY_HINTS) and not any(h in c for h in PCT_HINTS) and "CLAIMS" != c


def _is_pct(col):
    return any(h in col.upper() for h in PCT_HINTS)


def _fmt_value(col, v):
    if v is None:
        return ""
    if _is_money(col):
        return f"${v:,.0f}"
    if _is_pct(col):
        return f"{v:,.1f}%"
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def _col_def(col, rows, i):
    """Numbers right-aligned with thousands separators; money as $, rates as %."""
    d = {"field": col, "headerName": col.lower().replace("_", " ")}
    vals = [r[i] for r in rows if r[i] is not None][:50]
    if vals and all((isinstance(v, (int, float)) and not isinstance(v, bool)) or (isinstance(v, str) and NUMBER.match(v))
                    for v in vals):
        d["type"] = "rightAligned"
        d["cellClass"] = "num ag-right-aligned-cell"
        if _is_money(col):
            d["valueFormatter"] = {"function": "params.value == null ? '' : d3.format('$,.0f')(Number(params.value))"}
        elif _is_pct(col):
            d["valueFormatter"] = {"function": "params.value == null ? '' : d3.format(',.1f')(Number(params.value)) + '%'"}
        else:
            d["valueFormatter"] = {"function": "params.value == null ? '' : d3.format(',')(Number(params.value))"}
    return d


def _chart(cols, rows, kind, x, y):
    x, y = _match(cols, x), _match(cols, y)
    if kind not in ("bar", "line") or not x or not y or not rows:
        return None
    xi, yi = cols.index(x), cols.index(y)
    xs = [str(r[xi]) for r in rows]
    ys = [num(r[yi], None) for r in rows]
    if all(v is None for v in ys):
        return None
    if kind == "line":
        fig = base_fig(320)
        fig.add_trace(go.Scatter(x=xs, y=ys, mode="lines+markers", line=dict(color=SERIES_1, width=2),
                                 marker=dict(size=8, color=SERIES_1, line=dict(color="#fcfcfb", width=2)),
                                 hovertemplate="%{x}<br><b>%{y:,}</b> " + y.lower() + "<extra></extra>"))
        fig.update_xaxes(type="category")
        fig.update_yaxes(title=dict(text=y.lower().replace("_", " "), font=dict(color=INK2, size=11)))
    else:
        n = min(len(xs), 30)
        xs, ys = xs[:n], ys[:n]
        fig = base_fig(max(200, 28 * n + 40))
        fig.add_trace(go.Bar(x=ys, y=xs, orientation="h", marker=dict(color=SERIES_1, cornerradius=4),
                             text=[_fmt_value(y, v) for v in ys],
                             textposition="outside", cliponaxis=False, textfont=dict(color=INK2),
                             hovertemplate="%{y}<br><b>%{x:,}</b> " + y.lower() + "<extra></extra>"))
        fig.update_yaxes(autorange="reversed", showgrid=False, tickfont=dict(color=INK2, size=12.5), type="category",
                         ticks="outside", ticklen=10, tickcolor="rgba(0,0,0,0)", automargin=True)
        fig.update_xaxes(visible=False, range=[0, max(v or 0 for v in ys) * 1.15 or 1])
        fig.update_layout(bargap=0.5, margin=dict(l=8, r=40, t=8, b=8))
    return dcc.Graph(figure=fig, config={"displayModeBar": False})


def _result(title, summary, cols, rows, chart, persona, meta=None):
    blocked = askshield.claim_level_columns(cols) if persona == "cfo" else []
    if blocked:
        body = html.Div(f"This result lists individual claims ({', '.join(blocked)}). The CFO view shows aggregates "
                        "only. Ask for a total, rate or breakdown instead.", className="banner banner-warn")
    else:
        grid = dag.AgGrid(
            rowData=[dict(zip(cols, r)) for r in rows],
            columnDefs=[_col_def(c, rows, i) for i, c in enumerate(cols)],
            defaultColDef={"sortable": True, "resizable": True, "filter": True, "flex": 1, "minWidth": 110},
            style={"height": f"{min(420, 48 + 38 * max(len(rows), 1))}px", "width": "100%"},
            dashGridOptions={"rowHeight": 36, "headerHeight": 36})
        body = html.Div([c for c in (_chart(cols, rows, *chart) if chart else None, grid) if c is not None])
    return html.Section([
        html.Div([html.H2(title), html.Span(meta or "", className="card-sub")], className="card-head"),
        html.P(summary, className="answer") if summary else None,
        body,
        html.P(f"{len(rows):,} row{'s' if len(rows) != 1 else ''} · read-only, no patient-identifying data",
               className="card-sub"),
    ], className="card")


# ------------------------------------------------------------------------------------------
# Callbacks
# ------------------------------------------------------------------------------------------
def register(app, db):

    @app.callback(Output("ask-status", "children"), Output("ask-go", "disabled"), Input("ask-q", "id"))
    def status(_):
        ok, msg = askshield.mcp_status()
        key = letters.api_key_source()
        chips = [html.Span(("✓ " if ok else "✗ ") + msg, className="llm-on" if ok else "late")]
        chips.append(html.Span(f"✨ Claude on ({askshield.MODEL})", className="llm-on") if key else
                     html.Span(["Free-form questions need an Anthropic key: run ",
                                html.Code("~/dashserverskills/setup-llm-key.sh"),
                                ". Example questions work without one."], className="llm-off"))
        return chips, not (ok and key)

    @app.callback(Output("ask-result", "children"), Output("ask-history", "data"),
                  Input("ask-go", "n_clicks"), Input({"type": "ask-ex", "index": ALL}, "n_clicks"),
                  State("ask-q", "value"), State("persona", "value"),
                  State("coder", "value"), State("ask-history", "data"), prevent_initial_call=True)
    def run(_go, _ex, question, persona, coder, history):
        trig = ctx.triggered_id
        if not ctx.triggered or not ctx.triggered[0].get("value"):
            return no_update, no_update
        history = history or []
        t0 = time.perf_counter()
        kind = "ask_example" if isinstance(trig, dict) else "ask_question"
        try:
            if isinstance(trig, dict) and trig.get("type") == "ask-ex":
                ex = EXAMPLES[trig["index"]]
                cols, rows = askshield.run_sql(ex["sql"])
                out = _result(ex["q"], None, cols, rows, ex["chart"], persona, meta="example question")
                label = ex["q"]
            else:
                if not (question or "").strip():
                    return html.Div("Type a question first.", className="banner banner-warn"), no_update
                r = askshield.ask(question.strip(), persona, coder)
                a = r["answer"]
                meta = (f"{r['model']} · {r['seconds']:.0f}s · {r['usage']['input']:,} in / "
                        f"{r['usage']['output']:,} out tokens ({r['usage']['cache_read']:,} cached)")
                out = _result(a["title"], a["summary"], r["columns"], r["rows"],
                              (a["chart_type"], a["x_column"], a["y_column"]), persona, meta=meta)
                label = question.strip()
                db.log("ask_question", actor=persona, duration_ms=(time.perf_counter() - t0) * 1000,
                       tokens_in=r["usage"]["input"], tokens_out=r["usage"]["output"],
                       cost_usd=letters.estimate_cost(r["model"], r["usage"]["input"], r["usage"]["output"],
                                                      r["usage"]["cache_read"]),
                       details={"question": label[:300], "sql": a["sql"][:2000], "rows": len(r["rows"]),
                                "tool_calls": len(r["steps"]), "model": r["model"]})
        except askshield.AskError as e:
            # blocked queries (PHI / writes) are security-relevant: keep them in the log
            db.log(kind + "_failed", "WARN", actor=persona, duration_ms=(time.perf_counter() - t0) * 1000,
                   details={"error": str(e)[:500]})
            return error_box(str(e)), no_update
        if kind != "ask_question":
            db.log(kind, actor=persona, duration_ms=(time.perf_counter() - t0) * 1000, details={"label": label[:300]})
        history = ([{"label": label, "persona": PERSONAS.get(persona, {}).get("label", persona)}] + history)[:MAX_HISTORY]
        return out, history

    @app.callback(Output("ask-history-view", "children"), Input("ask-history", "data"))
    def show_history(history):
        if not history:
            return None
        return html.Section([html.H3("Recent questions (this session)", className="sub-h"),
                             html.Ul([html.Li(f"{h['label']} · {h['persona']}") for h in history],
                                     className="history")], className="card")

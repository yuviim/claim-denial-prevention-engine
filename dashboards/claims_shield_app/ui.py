"""FirstPass — shared UI tokens, formatting and components (no data access here)."""
import plotly.graph_objects as go
from dash import html

# ------------------------------------------------------------------------------------------
# Personas & screens
# ------------------------------------------------------------------------------------------
APP_NAME = "FirstPass"
APP_TAGLINE = "Get paid on the first pass"
GROUPS = [("work", "Work"), ("insights", "Insights"), ("platform", "Platform")]
SCREENS = [  # (slug, label, group, one-line description shown under the page title)
    ("command-center", "Command Center", "work", "Today's denial risk, cash at stake and what to fix first"),
    ("queue", "Pre-Submit Queue", "work", "Every pending claim scored in-database: fix, review or submit"),
    ("claim-detail", "Claim Detail", "work", "Why a claim is risky, factor by factor, with what-if fixes"),
    ("appeals", "Appeals", "work", "Denied claims worth appealing, with AI-drafted letters"),
    ("denial-analytics", "Denial Analytics", "insights", "Where denials come from and how they changed since go-live"),
    ("ask-shield", "Ask FirstPass", "insights", "Ask questions in plain English; answered with SQL on Exasol"),
    ("model-health", "Model Health", "platform", "Live accuracy, calibration and drift of the deployed models"),
    ("rules", "Rules & Alerts", "platform", "Routing thresholds, guardrails and alerting, with what-if and audit"),
    ("integrations", "Integrations", "platform", "EHR federation, FHIR R4 sync and Kafka streaming, live"),
    ("logs", "Activity & Logs", "platform", "Who did what, service health and AI cost"),
]
PERSONAS = {
    "billing_manager": {"label": "Billing Manager", "screens": [s[0] for s in SCREENS], "claim_level": True,
                        "can_approve": True},
    "coder": {"label": "Coder", "screens": ["command-center", "queue", "claim-detail", "ask-shield"],
              "claim_level": True, "can_approve": False},
    "cfo": {"label": "CFO", "screens": ["command-center", "denial-analytics", "ask-shield"], "claim_level": False,
            "can_approve": False},
}


def scope_coder(persona, coder):
    """Coder persona sees only their own claims; other personas see everything."""
    return coder if (persona == "coder" and coder) else ""


def actor(persona, coder):
    return f"coder:{coder}" if persona == "coder" and coder else (persona or "unknown")


# ------------------------------------------------------------------------------------------
# Visual tokens (validated reference palette; light mode)
# ------------------------------------------------------------------------------------------
INK, INK2, MUTED = "#0f172a", "#475569", "#64748b"          # slate text ramp (FirstPass clean-light theme)
SURFACE, GRID, AXIS, BAND = "#ffffff", "#efeeec", "#d6d3d1", "#f5f5f4"
SERIES_1, DE_EMPHASIS = "#27272a", "#d9d8d2"
GOOD_TEXT, CRITICAL = "#006300", "#d03b3b"
STATUS = {  # reserved status colours - always paired with an icon and a label
    "BLOCK": {"color": "#d03b3b", "icon": "⊘", "label": "Block", "hint": "Fix before submitting"},
    "REVIEW": {"color": "#fab219", "icon": "⚠", "label": "Review", "hint": "Coder / biller review"},
    "AUTO_SUBMIT": {"color": "#0ca30c", "icon": "✓", "label": "Auto-submit", "hint": "Clean - send to payer"},
    "UNSCORED": {"color": "#898781", "icon": "•", "label": "Unscored", "hint": "Run shield_score_claims"},
}
FONT = '"Plus Jakarta Sans", Inter, system-ui, -apple-system, "Segoe UI", sans-serif'


# ------------------------------------------------------------------------------------------
# Formatting
# ------------------------------------------------------------------------------------------
def num(v, default=0.0):
    try:
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


def usd(v):
    v = num(v)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(v) >= div:
            return f"${v / div:,.1f}{suf}"
    return f"${v:,.0f}"


def pct(v, digits=1):
    return "—" if v is None else f"{v * 100:.{digits}f}%"


def rate(n, d):
    d = num(d)
    return None if d == 0 else num(n) / d


def delta(cur, prior, *, lower_is_better=True, unit="pp", label="vs prior period"):
    """Delta chip: arrow icon + text + colour (never colour alone)."""
    if cur is None or prior is None:
        return html.Span("no prior period", className="kpi-delta muted")
    diff = cur - prior
    if unit == "pp":
        text, flat = f"{abs(diff) * 100:.1f} pp {label}", abs(diff) < 0.0005
    else:
        rel = diff / prior if prior else 0
        text, flat = f"{abs(rel) * 100:.0f}% {label}", abs(rel) < 0.005
    if flat:
        return html.Span(f"→ flat {label}", className="kpi-delta muted")
    good = (diff < 0) == lower_is_better
    arrow = "▼" if diff < 0 else "▲"
    return html.Span(f"{arrow} {text}", className="kpi-delta", style={"color": GOOD_TEXT if good else CRITICAL})


# ------------------------------------------------------------------------------------------
# Components
# ------------------------------------------------------------------------------------------
def kpi(title, value, *details, accent=None):
    return html.Div([
        html.Div(title, className="kpi-title"),
        html.Div(value, className="kpi-value", style={"color": accent} if accent else None),
        *[html.Div(d, className="kpi-detail") for d in details if d is not None],
    ], className="kpi-card")


def card(title, subtitle, body, extra=None, className="card"):
    return html.Section([
        html.Div([html.Div([html.H2(title), html.P(subtitle, className="card-sub")]), extra], className="card-head"),
        body,
    ], className=className)


def status_chip(action):
    s = STATUS.get(action, STATUS["UNSCORED"])
    return html.Span([html.Span(s["icon"], className="chip-icon", **{"aria-hidden": "true"}), s["label"]],
                     className="chip", style={"borderColor": s["color"], "--chip": s["color"]})


def risk_badge(score, big=False):
    score = num(score)
    return html.Span(f"{score:.0f}", className="risk" + (" risk-big" if big else ""),
                     title="Denial risk score (0-100) = model probability x 100",
                     style={"--fill": f"{min(score, 100):.0f}%"})


def error_box(message):
    return html.Div([html.Strong("Exasol query failed"), html.Pre(str(message or "Unknown error"))],
                    className="banner banner-error", role="alert")


def placeholder(label):
    return html.Div([html.H2(label), html.P("This screen is planned and will be built in a later brick.",
                                            className="card-sub")], className="card placeholder")


# ------------------------------------------------------------------------------------------
# Plotly
# ------------------------------------------------------------------------------------------
def base_fig(height):
    fig = go.Figure()
    fig.update_layout(
        height=height, margin=dict(l=8, r=24, t=12, b=8), paper_bgcolor=SURFACE, plot_bgcolor=SURFACE,
        font=dict(family=FONT, size=12, color=INK2), showlegend=False, hovermode="closest",
        hoverlabel=dict(bgcolor="#ffffff", bordercolor=AXIS, font=dict(family=FONT, color=INK, size=12)),
    )
    fig.update_xaxes(showgrid=False, linecolor=AXIS, tickfont=dict(color=MUTED), ticks="outside", tickcolor=AXIS)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, showline=False, tickfont=dict(color=MUTED))
    return fig


def message_fig(message, height=300):
    fig = base_fig(height)
    fig.add_annotation(text=message, showarrow=False, font=dict(color=MUTED, size=13))
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return fig


def error_fig(rows, height=300):
    return message_fig("Query failed: " + str(rows[0].get("_error", ""))[:140], height)


# one neutral loading indicator everywhere (no brand / series colour); hidden for fast (<250 ms) updates
LOADER_COLOR = "#94a3b8"
LOADER = {"type": "dot", "color": LOADER_COLOR, "delay_show": 250}

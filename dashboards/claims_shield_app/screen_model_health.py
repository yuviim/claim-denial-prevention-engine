"""
Screen 7 - Model Health (Billing Manager).

* Deployed model: read from BucketFS INSIDE Exasol (STARTER_KIT.MODEL_INFO) - what actually scores claims
* Live performance: monthly AUC / F1 / precision / recall on adjudicated claims scored in-database
* Calibration: predicted vs observed denial rate by score decile (recent claims)
* Drift: PSI per feature + prediction, computed in-database (STARTER_KIT.FEATURE_DRIFT)
* MLflow: registry versions, `champion` alias and run metrics via the MLflow REST API (127.0.0.1:5001),
  cross-checked against the BucketFS deployment
"""
import json
import urllib.parse
import urllib.request

import dash_ag_grid as dag
import plotly.graph_objects as go
from dash import Input, Output, State, dcc, html

from ui import GOOD_TEXT, CRITICAL, INK2, MUTED, SERIES_1, base_fig, card, error_box, kpi, message_fig, num

Q = "queries/model_health/"
GO_LIVE = "2026-05-31"
MLFLOW = "http://127.0.0.1:5001"
REGISTERED = {"denial_risk_scorer": "claims_shield_denial_risk", "prior_auth_predictor": "claims_shield_prior_auth",
              "coding_accuracy_checker": "claims_shield_coding_checker"}
PSI_STATUS = [(0.25, "Significant shift", "#d03b3b", "⚠"), (0.10, "Moderate shift", "#fab219", "▲"),
              (-1, "Stable", "#0ca30c", "✓")]
F1_COLOR = "#eb6834"   # categorical slot 2 (AUC = slot 1)


def _mlflow(path, **params):
    url = f"{MLFLOW}/api/2.0/mlflow/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
    with urllib.request.urlopen(url, timeout=4) as r:
        return json.loads(r.read())


def _psi_status(psi):
    return next(s for s in PSI_STATUS if psi > s[0])


def layout(params=None):
    return html.Div([
        dcc.Store(id="mh-drift-data"),
        html.Div([html.Button("↻ Refresh", id="mh-refresh", n_clicks=0, className="btn"),
                  html.Span(id="mh-asof", className="asof")], className="filters"),
        dcc.Loading(html.Div(id="mh-kpis", className="kpi-row kpi-row-4"), type="dot", color=SERIES_1),
        html.Div(id="mh-recommendation"),
        html.Div([
            card("Live performance by month", "Denial-risk model on adjudicated claims, scored in Exasol",
                 dcc.Loading(dcc.Graph(id="mh-perf", config={"displayModeBar": False}), type="dot", color=SERIES_1)),
            card("Calibration (last 120 days)", "Predicted vs observed denial rate by risk-score decile",
                 dcc.Loading(dcc.Graph(id="mh-calib", config={"displayModeBar": False}), type="dot", color=SERIES_1)),
        ], className="grid-2"),
        html.Div([
            card("Feature & prediction drift (PSI)",
                 "Training window vs last 30 days + pending, computed in-database · click a feature",
                 dcc.Loading(html.Div(id="mh-drift"), type="dot", color=SERIES_1)),
            card("Distribution shift", "Share of claims per bin: training baseline vs current",
                 dcc.Graph(id="mh-drift-detail", config={"displayModeBar": False})),
        ], className="grid-2"),
        html.Div([
            card("Deployed in Exasol", "Read from BucketFS models/CURRENT inside the database",
                 dcc.Loading(html.Div(id="mh-deployed"), type="dot", color=SERIES_1)),
            card("MLflow model registry", f"{MLFLOW} · 'champion' must match the BucketFS deployment",
                 dcc.Loading(html.Div(id="mh-mlflow"), type="dot", color=SERIES_1)),
        ], className="grid-2"),
    ])


def _perf_figure(rows, test_auc):
    fig = base_fig(320)
    x = [r["SVC_MONTH"] for r in rows]
    auc = [num(r["AUC"], None) for r in rows]
    f1 = []
    for r in rows:
        tp, fp, fn = num(r["TP"]), num(r["FP"]), num(r["FN"])
        f1.append(2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) else None)
    fig.add_shape(type="line", x0=GO_LIVE[:7], x1=GO_LIVE[:7], y0=0, y1=1, yref="paper",
                  line=dict(color=INK2, width=1, dash="dash"))
    fig.add_annotation(x=GO_LIVE[:7], y=1, yref="paper", text="go-live · out-of-sample →", showarrow=False,
                       xanchor="left", yanchor="top", xshift=4, font=dict(size=11, color=INK2))
    fig.add_annotation(x=GO_LIVE[:7], y=1, yref="paper", text="← training data (in-sample)", showarrow=False,
                       xanchor="right", yanchor="top", xshift=-4, font=dict(size=11, color=MUTED))
    if test_auc:
        fig.add_hline(y=test_auc, line=dict(color=MUTED, width=1, dash="dot"))
        fig.add_annotation(x=x[0], y=test_auc, text=f"test AUC {test_auc:.3f}", showarrow=False, xanchor="left",
                           yanchor="bottom", font=dict(size=11, color=MUTED))
    for name, ys, color in (("AUC", auc, SERIES_1), ("F1 @ threshold", f1, F1_COLOR)):
        fig.add_trace(go.Scatter(x=x, y=ys, name=name, mode="lines+markers", line=dict(color=color, width=2),
                                 marker=dict(size=7, color=color, line=dict(color="#fcfcfb", width=2)),
                                 customdata=[[int(num(r["CLAIMS"])), int(num(r["DENIED"]))] for r in rows],
                                 hovertemplate=name + " %{y:.3f}<br>%{x} · %{customdata[0]:,} claims, "
                                                      "%{customdata[1]:,} denied<extra></extra>"))
    fig.update_yaxes(range=[0, 1], tickformat=".1f")
    fig.update_xaxes(type="category", dtick=3)
    fig.update_layout(showlegend=True, legend=dict(orientation="h", y=1.1, x=0, font=dict(color=INK2)))
    return fig


def _calib_figure(rows):
    fig = base_fig(320)
    top = max([num(r["PREDICTED"]) for r in rows] + [num(r["OBSERVED"]) for r in rows] + [0.05]) * 1.1
    fig.add_trace(go.Scatter(x=[0, top], y=[0, top], mode="lines", line=dict(color=MUTED, width=1, dash="dot"),
                             hoverinfo="skip", name="perfect calibration"))
    fig.add_trace(go.Scatter(x=[num(r["PREDICTED"]) for r in rows], y=[num(r["OBSERVED"]) for r in rows],
                             mode="lines+markers", line=dict(color=SERIES_1, width=2), name="model",
                             marker=dict(size=8, color=SERIES_1, line=dict(color="#fcfcfb", width=2)),
                             customdata=[[int(num(r["DECILE"])), int(num(r["CLAIMS"]))] for r in rows],
                             hovertemplate="decile %{customdata[0]} (%{customdata[1]:,} claims)<br>predicted "
                                           "%{x:.1%} · observed %{y:.1%}<extra></extra>"))
    fig.update_xaxes(range=[0, top], tickformat=".0%", title=dict(text="predicted P(denial)",
                                                                  font=dict(size=11, color=MUTED)))
    fig.update_yaxes(range=[0, top], tickformat=".0%", title=dict(text="observed denial rate",
                                                                  font=dict(size=11, color=MUTED)))
    return fig


def register(app, db):
    has_error = db.has_error

    @app.callback(Output("mh-kpis", "children"), Output("mh-recommendation", "children"), Output("mh-perf", "figure"),
                  Output("mh-calib", "figure"), Output("mh-drift", "children"), Output("mh-drift-data", "data"),
                  Output("mh-deployed", "children"), Output("mh-mlflow", "children"), Output("mh-asof", "children"),
                  Input("mh-refresh", "n_clicks"))
    def load(_n):
        info = db.row(Q + "model_info.sql")
        if has_error(info):
            err = error_box(info["_error"])
            return [err], None, message_fig("No data"), message_fig("No data"), err, None, err, None, ""
        m = json.loads(info["MANIFEST"])
        dr = m["models"]["denial_risk_scorer"]
        threshold = float(dr["threshold"]) * 100
        test_auc = dr["metrics"]["test"]["roc_auc"]

        perf = db.rows(Q + "perf_monthly.sql", threshold=threshold)
        calib = db.rows(Q + "calibration.sql", days=120)
        drift = db.rows(Q + "drift.sql", go_live=GO_LIVE)
        perf = [] if has_error(perf) else perf
        calib = [] if has_error(calib) else calib
        drift = [] if has_error(drift) else drift

        recent = [r for r in perf if r["SVC_MONTH"] >= GO_LIVE[:7]][-3:]
        live_auc = sum(num(r["AUC"]) * num(r["CLAIMS"]) for r in recent) / max(sum(num(r["CLAIMS"]) for r in recent), 1) \
            if recent else None
        tp, fp, fn = (sum(num(r[k]) for r in recent) for k in ("TP", "FP", "FN"))
        live_f1 = 2 * tp / (2 * tp + fp + fn) if (2 * tp + fp + fn) else None
        ece = (sum(abs(num(r["PREDICTED"]) - num(r["OBSERVED"])) * num(r["CLAIMS"]) for r in calib)
               / max(sum(num(r["CLAIMS"]) for r in calib), 1)) if calib else None
        psi = {r["FEATURE"]: num(r["PSI"]) for r in drift}
        n_sig = sum(1 for v in psi.values() if v > 0.25)
        n_mod = sum(1 for v in psi.values() if 0.10 < v <= 0.25)
        pred_psi = psi.get("risk_score (prediction)")
        auc_drop = (test_auc - live_auc) if live_auc is not None else 0

        def tone(bad):
            return {"color": CRITICAL if bad else GOOD_TEXT}

        cards = [
            kpi("Live AUC (last 3 months)", f"{live_auc:.3f}" if live_auc else "—",
                html.Span(f"{'▼' if auc_drop > 0 else '▲'} {abs(auc_drop):.3f} vs test AUC {test_auc:.3f}",
                          style=tone(auc_drop > 0.05)), f"{int(sum(num(r['CLAIMS']) for r in recent)):,} adjudicated claims"),
            kpi(f"F1 @ risk {threshold:.0f}", f"{live_f1:.3f}" if live_f1 is not None else "—",
                f"test F1 {dr['metrics']['test']['f1']:.3f} · precision {tp / max(tp + fp, 1):.2f} · "
                f"recall {tp / max(tp + fn, 1):.2f}"),
            kpi("Calibration error", f"{ece * 100:.2f} pp" if ece is not None else "—",
                "mean |predicted − observed| across deciles", html.Span(
                    "✓ well calibrated" if ece is not None and ece < 0.02 else "⚠ check calibration",
                    style=tone(not (ece is not None and ece < 0.02)))),
            kpi("Drift (significant / moderate)", f"{n_sig} / {n_mod}", f"{len(psi)} features + prediction monitored",
                f"prediction PSI {pred_psi:.3f}" if pred_psi is not None else None),
        ]
        reasons = []
        if auc_drop > 0.05:
            reasons.append(f"live AUC is {auc_drop:.3f} below test")
        if n_sig:
            reasons.append(f"{n_sig} feature(s) with PSI > 0.25")
        if ece is not None and ece >= 0.02:
            reasons.append("calibration error ≥ 2 pp")
        rec = html.Div([html.B("⚠ Retraining recommended: "), "; ".join(reasons) + ". Retrain in "
                        "training/claims_shield_training.ipynb, deploy as v2, then PROMOTE and sync MLflow."],
                       className="banner banner-warn") if reasons else \
            html.Div([html.B("✓ Model healthy. "), f"Deployed {m['current']} performs at test level, is "
                      "calibrated, and no feature shows significant drift. No retraining needed."],
                     className="banner banner-ok")

        drift_rows = []
        for r in sorted(drift, key=lambda r: -num(r["PSI"])):
            label, color, icon = _psi_status(num(r["PSI"]))[1:]
            drift_rows.append({"FEATURE": r["FEATURE"], "PSI": round(num(r["PSI"]), 4), "STATUS": f"{icon} {label}",
                               "BASELINE_MEAN": r.get("BASELINE_MEAN"), "CURRENT_MEAN": r.get("CURRENT_MEAN"),
                               "N": f"{int(num(r['BASELINE_N'])):,} → {int(num(r['CURRENT_N'])):,}"})
        drift_grid = dag.AgGrid(
            id="mh-drift-grid", rowData=drift_rows, style={"height": "380px", "width": "100%"},
            columnDefs=[{"field": "FEATURE", "headerName": "Feature", "flex": 1, "minWidth": 170},
                        {"field": "PSI", "width": 90, "type": "rightAligned",
                         "cellStyle": {"function": "({background: 'linear-gradient(90deg, #cde2fb ' + "
                                                   "Math.min(params.value * 400, 100) + '%, transparent ' + "
                                                   "Math.min(params.value * 400, 100) + '%)'})"}},
                        {"field": "STATUS", "headerName": "Status", "width": 150,
                         "cellClassRules": {"coding-fail": "x.includes('Significant')",
                                            "coding-warn": "x.includes('Moderate')", "route-auto": "x.includes('Stable')"}},
                        {"field": "N", "headerName": "Baseline → current n", "width": 170}],
            defaultColDef={"sortable": True, "resizable": True},
            dashGridOptions={"rowHeight": 34, "rowSelection": {"mode": "singleRow", "checkboxes": False,
                                                               "enableClickSelection": True}})
        drift_data = {r["FEATURE"]: json.loads(r["BINS"]) for r in drift}

        model_rows = []
        for key, mm in m["models"].items():
            t = mm["metrics"].get("test", {})
            model_rows.append(html.Tr([html.Td(key, className="mono"), html.Td(mm["file"], className="mono"),
                                       html.Td(f"{t.get('roc_auc', 0):.3f}", className="num"),
                                       html.Td(f"{t.get('f1', 0):.3f}", className="num"),
                                       html.Td(f"{mm.get('threshold', mm.get('warn_threshold', 0)):.2f}", className="num")]))
        deployed = [
            html.Div([html.Span(f"models/{m['current']}", className="chip chip-neutral"),
                      html.Span(f"trained {m['created_at'][:16].replace('T', ' ')} UTC · train {m['training_window']['train_val']} "
                                f"· test {m['training_window']['test']}", className="card-sub")], className="fix-row"),
            html.Table([html.Thead(html.Tr([html.Th(h) for h in ("UDF", "Artifact", "Test AUC", "Test F1", "Threshold")])),
                        html.Tbody(model_rows)], className="worklist compact"),
            html.P(" · ".join(f"{k} {v}" for k, v in m["libraries"].items()), className="card-sub"),
            html.Details([html.Summary(f"{len(m['files'])} files, SHA-256 verified at deploy"),
                          html.Ul([html.Li([html.Code(f), " ", html.Span(h[:16] + "…", className="mono-sm")])
                                   for f, h in m["files"].items()])], className="details"),
        ]

        try:
            reg_rows, mismatches = [], 0
            for udf, name in REGISTERED.items():
                mv = _mlflow("registered-models/alias", name=name, alias="champion")["model_version"]
                run = _mlflow("runs/get", run_id=mv["run_id"])["run"]
                metrics = {x["key"]: x["value"] for x in run["data"].get("metrics", [])}
                tags = {x["key"]: x["value"] for x in mv.get("tags", [])}
                ok = tags.get("bucketfs_version") == m["current"]
                mismatches += 0 if ok else 1
                link = f"{MLFLOW}/#/experiments/{run['info']['experiment_id']}/runs/{mv['run_id']}"
                reg_rows.append(html.Tr([
                    html.Td(name, className="mono"), html.Td(f"v{mv['version']}", className="num"),
                    html.Td(html.Span(("✓ " if ok else "✗ ") + (tags.get("bucketfs_version") or "not deployed"),
                                      style={"color": GOOD_TEXT if ok else CRITICAL})),
                    html.Td(f"{metrics.get('test_roc_auc', 0):.3f}", className="num"),
                    html.Td(html.A(mv["run_id"][:8] + " ↗", href=link, target="_blank"))]))
            mlflow_view = [
                html.Table([html.Thead(html.Tr([html.Th(h) for h in ("Registered model", "Champion", "BucketFS",
                                                                     "Test AUC", "Run")])),
                            html.Tbody(reg_rows)], className="worklist compact"),
                html.Div(("✓ MLflow champions match the deployment in Exasol." if not mismatches else
                          f"✗ {mismatches} model(s) out of sync: run monitoring/sync_registry.py"),
                         className="banner " + ("banner-ok" if not mismatches else "banner-warn")),
            ]
        except Exception as e:
            mlflow_view = html.Div(f"MLflow unreachable at {MLFLOW} ({type(e).__name__}). Start it with "
                                   "monitoring/start_mlflow.sh.", className="banner banner-warn")
        asof = f"Deployed {m['current']} · performance from {len(perf)} months of adjudicated claims"
        return (cards, rec, _perf_figure(perf, test_auc) if perf else message_fig("No data"),
                _calib_figure(calib) if calib else message_fig("No data"), drift_grid, drift_data, deployed,
                mlflow_view, asof)

    @app.callback(Output("mh-drift-detail", "figure"), Input("mh-drift-grid", "selectedRows"),
                  Input("mh-drift-data", "data"), State("mh-drift-grid", "rowData"))
    def detail(selected, data, rows):
        if not data:
            return message_fig("No drift data", 380)
        feature = (selected[0]["FEATURE"] if selected else (rows[0]["FEATURE"] if rows else None))
        bins = data.get(feature) or []
        if not bins:
            return message_fig("No bins", 380)
        fig = base_fig(380)
        labels = [b["bin"] for b in bins]
        for name, key, color in (("Training baseline", "baseline", "#a9a8a2"), ("Current", "current", SERIES_1)):
            fig.add_trace(go.Bar(x=labels, y=[b[key] for b in bins], name=name, marker=dict(color=color, cornerradius=3),
                                 hovertemplate=name + "<br>%{x}: %{y:.1%}<extra></extra>"))
        fig.update_yaxes(tickformat=".0%")
        fig.update_xaxes(type="category", tickangle=-30)
        fig.update_layout(barmode="group", bargap=0.25, bargroupgap=0.08, showlegend=True,
                          margin=dict(t=64), legend=dict(orientation="h", y=1.02, yanchor="bottom", x=1,
                                                         xanchor="right", font=dict(color=INK2)),
                          title=dict(text=f"{feature} · PSI {sum(b['psi'] for b in bins):.3f}", y=0.97, yanchor="top",
                                     font=dict(size=13, color=INK2), x=0.01))
        return fig

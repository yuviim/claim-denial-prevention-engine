#!/usr/bin/env python3
"""
Publish the Claims Shield Dash app to Dash Server through its MCP control plane.

    python3 dashboards/publish.py              # validate -> build -> deploy live (auto-rollback)
    python3 dashboards/publish.py --preview    # deploy to /preview/claims-shield/<rev> only

Source of truth: dashboards/claims_shield_app/. Two files are owned by Dash Server and never
overwritten: dash_server_exasol.py (runtime helper) and dash-app.json (profile binding).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from mcp_call import call_tool  # noqa: E402

APP = "claims-shield"
PROFILE = "claims-shield-app"   # least-privilege app user (udfs/setup_app_user.py)
SRC = Path(__file__).parent / "claims_shield_app"
SERVER_OWNED = {"dash_server_exasol.py", "dash-app.json"}
SCAFFOLD_DEMO_PREFIXES = ("queries/system/", "queries/business/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true")
    args = ap.parse_args()

    files = [{"path": p.relative_to(SRC).as_posix(), "content": p.read_text()}
             for p in sorted(SRC.rglob("*")) if p.is_file() and p.name not in SERVER_OWNED
             and "__pycache__" not in p.parts and not p.name.startswith(".")]
    call_tool("app_put_files", {"name": APP, "files": files})
    print(f"put {len(files)} files: " + ", ".join(f["path"] for f in files))

    manifest = json.loads(call_tool("app_read_file", {"name": APP, "path": "dash-app.json"})["content"])
    want = {"title": "FirstPass", "description": "Claims denial prevention: in-database ML scoring, federation, "
                                                   "FHIR and streaming on Exasol"}
    if manifest["data_sources"]["primary"]["profile"] != PROFILE or any(manifest.get(k) != v for k, v in want.items()):
        manifest["data_sources"]["primary"]["profile"] = PROFILE
        manifest.update(want)
        call_tool("app_put_files", {"name": APP, "files": [{"path": "dash-app.json",
                                                            "content": json.dumps(manifest, indent=2) + "\n"}]})
        print(f"bound data_sources.primary.profile -> {PROFILE}")

    listing = call_tool("app_list_files", {"name": APP})["draft"]["files"]
    stale = [f for f in listing if f.startswith(SCAFFOLD_DEMO_PREFIXES)]
    for f in stale:
        call_tool("app_delete_file", {"name": APP, "path": f})
    if stale:
        print(f"removed {len(stale)} scaffold demo queries")

    v = call_tool("app_validate", {"name": APP})
    val = v.get("validation", v)
    if not val.get("is_valid"):
        print(json.dumps(val, indent=1, default=str)[:6000])
        raise SystemExit("validation failed")
    warnings = [i for i in val.get("exasol", {}).get("issues", []) if i.get("level") == "warning"]
    print(f"validate: ok ({len(warnings)} Exasol warnings)")
    for w in warnings:
        print(f"   warn {w['path']}: {w['message'][:110]}")

    d = call_tool("app_deploy_draft", {"name": APP, "deployment_target": "preview" if args.preview else "live",
                                       "auto_rollback_on_health_failure": not args.preview})
    rev = d.get("revision") or d.get("current_revision") or {}
    print("deploy:", json.dumps({k: d.get(k) for k in ("status", "browser_url", "preview_url") if d.get(k)} or
                                {"revision": rev.get("revision_number"), "keys": list(d)[:12]}, default=str))

    h = call_tool("app_run_healthcheck", {"name": APP, "target": "preview" if args.preview else "live"})
    probes = (h.get("health") or {}).get("probes", [])
    failed = [p for p in probes if p.get("status") not in ("passed", "skipped", "not_applicable")]
    print("healthcheck: " + ", ".join(f"{p['name']}={p['status']}" for p in probes))
    print(("UNHEALTHY: " + str(failed)[:2000]) if failed else f"live at {h['app']['browser_url']}")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()

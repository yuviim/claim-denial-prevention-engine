#!/usr/bin/env python3
"""
Minimal client for the Dash Server MCP endpoint (JSON-RPC over HTTP).

    python3 mcp_call.py tools                              # list tool names
    python3 mcp_call.py schema app_put_files               # a tool's input schema
    python3 mcp_call.py resource dash://meta/app-authoring-guide
    python3 mcp_call.py tool app_run_healthcheck '{"name": "claims-shield"}'
    python3 mcp_call.py tool app_put_files @args.json      # arguments from a file
"""
from __future__ import annotations

import json
import sys
import urllib.request

URL = "http://127.0.0.1:5100/mcp"


def rpc(method: str, params: dict | None = None) -> dict:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
    req = urllib.request.Request(URL, data=body, headers={"content-type": "application/json",
                                                         "accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=900) as r:
        resp = json.loads(r.read())
    if "error" in resp:
        raise SystemExit(f"MCP error: {json.dumps(resp['error'], indent=1)}")
    return resp["result"]


def call_tool(name: str, args: dict) -> object:
    res = rpc("tools/call", {"name": name, "arguments": args})
    if "structuredContent" in res:
        out = res["structuredContent"]
    else:
        texts = [c.get("text", "") for c in res.get("content", []) if c.get("type") == "text"]
        try:
            out = json.loads(texts[0]) if len(texts) == 1 else texts
        except (json.JSONDecodeError, IndexError):
            out = texts
    if res.get("isError"):
        print(json.dumps(out, indent=1, default=str), file=sys.stderr)
        raise SystemExit(f"tool {name} returned isError=true")
    return out


def read_resource(uri: str) -> str:
    res = rpc("resources/read", {"uri": uri})
    return "\n".join(c.get("text", "") for c in res.get("contents", []))


def main(argv):
    if not argv:
        print(__doc__); return
    cmd = argv[0]
    if cmd == "tools":
        for t in rpc("tools/list")["tools"]:
            print(t["name"])
    elif cmd == "schema":
        t = next(t for t in rpc("tools/list")["tools"] if t["name"] == argv[1])
        print(t.get("description", "")); print(json.dumps(t["inputSchema"], indent=1))
    elif cmd == "resource":
        print(read_resource(argv[1]))
    elif cmd == "tool":
        raw = argv[2] if len(argv) > 2 else "{}"
        args = json.load(open(raw[1:])) if raw.startswith("@") else json.loads(raw)
        print(json.dumps(call_tool(argv[1], args), indent=1, default=str))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

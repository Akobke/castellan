#!/usr/bin/env python3
"""Stand-in for the Claude Code CLI. Replays the stream-json shapes captured from version 2.1.314.

The adapter scrubs the environment, so behavior comes from scenario.json next to this file.
"""
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

here = Path(__file__).resolve().parent
scenario = json.loads((here / "scenario.json").read_text()) if (here / "scenario.json").exists() else {}
argv = sys.argv[1:]


def emit(**event):
    print(json.dumps(event), flush=True)


def flag(name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


if argv[:1] == ["--version"]:
    print("2.1.314 (Claude Code)")
    sys.exit()
if argv[:2] == ["auth", "status"]:
    print(json.dumps(scenario.get("auth", {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty", "subscriptionType": "pro"})))
    sys.exit()

if argv[:2] == ["auth", "login"]:
    (here / "login_env.json").write_text(json.dumps(dict(os.environ)))
    print("Opening browser to sign in…\nIf the browser didn't open, visit: https://claude.com/cai/oauth/authorize?code=true&state=abc", flush=True)
    sys.stdout.write("Paste code here if prompted > ")
    sys.stdout.flush()
    if sys.stdin.readline().strip() != "right-code-right-code#state-state-state-1":
        print("Login failed: That code wasn't accepted. Sign in again to get a new code.")
        sys.exit(1)
    (here / "scenario.json").write_text("{}")
    print("Login successful")
    sys.exit()

prompt = sys.stdin.read()
(here / "last_run.json").write_text(json.dumps({"argv": argv, "env": dict(os.environ), "prompt": prompt, "system": Path(flag("--system-prompt-file")).read_text()}))
if scenario.get("crash"):
    sys.stderr.write(scenario["crash"])
    sys.exit(1)
if scenario.get("missing_session") and "--resume" in argv:
    sys.stderr.write("No conversation found with session ID: " + flag("--resume"))
    sys.exit(1)
session = flag("--resume") or "11111111-2222-3333-4444-555555555555"
servers = [{"name": "castellan", "status": "connected"}] if "--mcp-config" in argv else []
emit(type="system", subtype="init", session_id=session, apiKeySource=scenario.get("api_key_source", "none"), mcp_servers=servers, model="claude-test")
if scenario.get("hang"):
    (here / "pid").write_text(str(os.getpid()))
    time.sleep(120)
if scenario.get("error"):
    emit(type="assistant", parent_tool_use_id=None, error=scenario.get("category"), message={"content": [{"type": "text", "text": scenario["error"]}]})
    emit(type="result", subtype="success", is_error=True, result=scenario["error"], session_id=session, usage={})
    sys.exit(1)

text = scenario.get("text", "PONG")
if scenario.get("tool"):
    server = json.loads(Path(flag("--mcp-config")).read_text())["mcpServers"]["castellan"]

    def rpc(method, params, ident=1):
        body = json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params}).encode()
        request = urllib.request.Request(server["url"], body, {**server["headers"], "Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
        raw = urllib.request.urlopen(request).read().decode()
        data = next((ln[6:] for ln in raw.splitlines() if ln.startswith("data: ")), raw)
        return json.loads(data)["result"]

    rpc("initialize", {"protocolVersion": "2025-06-18"})
    names = [t["name"] for t in rpc("tools/list", {})["tools"]]
    assert scenario["tool"]["name"] in names, names
    text = rpc("tools/call", scenario["tool"])["content"][0]["text"]
emit(type="stream_event", parent_tool_use_id=None, event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})
emit(type="assistant", parent_tool_use_id=None, message={"content": [{"type": "text", "text": text}]})
emit(type="rate_limit_event", rate_limit_info=scenario.get("limits", {"status": "allowed", "isUsingOverage": False}))
result = dict(type="result", subtype="success", is_error=False, result=text, session_id=session, total_cost_usd=1.23,
              usage={"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 3})
if "--json-schema" in argv and "structured" in scenario:
    result["structured_output"] = scenario["structured"]
emit(**result)

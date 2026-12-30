#!/usr/bin/env python3
"""Stand-in for the Codex CLI. Replays shapes captured from version 0.180.0 (events, app-server answers, sign-in text)."""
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


if argv[0] == "app-server":
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        window = {"usedPercent": scenario.get("used", 20), "windowDurationMins": 300, "resetsAt": scenario.get("resets_at", int(time.time()) + 3600)}
        result = {
            "initialize": {"userAgent": "x"},
            "account/read": {"account": scenario.get("account", {"type": "chatgpt", "email": "someone@example.org", "planType": "plus"}), "requiresOpenaiAuth": True},
            "account/rateLimits/read": {"rateLimits": {"primary": window, "secondary": None, "credits": {"hasCredits": scenario.get("credits", False), "unlimited": False, "balance": "5"}},
                                        "ordinaryUsageAllowed": scenario.get("included", True)},
            "model/list": {"data": [{"id": "gpt-big", "displayName": "GPT Big", "isDefault": True, "hidden": False, "inputModalities": ["text", "image"],
                                     "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}]},
                                    {"id": "gpt-old", "hidden": True, "inputModalities": ["text"]}]},
        }[msg["method"]]
        emit(method="remoteControl/status/changed", params={})
        emit(id=msg["id"], result=result)
    sys.exit()

if argv[:2] == ["login", "--device-auth"]:
    print("\nFollow these steps\n\n1. Open this link\n   \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m\n\n2. Enter this one-time code\n   \x1b[94mABCD-EFGH5\x1b[0m\n", flush=True)
    while not (here / "approved").exists():
        time.sleep(0.05)
    (here / "scenario.json").write_text("{}")
    print("Successfully logged in")
    sys.exit()

prompt = sys.stdin.read()
config = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "-c")
files = {n: json.loads(Path(argv[argv.index(f) + 1]).read_text()) for n, f in (("schema", "--output-schema"),) if f in argv}
(here / "last_run.json").write_text(json.dumps({"argv": argv, "env": dict(os.environ), "prompt": prompt, "system": Path(json.loads(config["model_instructions_file"])).read_text(), **files}))
if "resume" in argv and scenario.get("missing_session"):
    sys.stderr.write("Warning: something is deprecated.\nError: thread/resume: thread/resume failed: no rollout found for thread id x (code -32600)")
    sys.exit(1)
emit(type="thread.started", thread_id="01a2c7f0-c10a-7512-9872-005625cd84e0")
emit(type="turn.started")
if scenario.get("error"):
    emit(type="error", message=scenario["error"])
    emit(type="turn.failed", error={"message": scenario["error"]})
    sys.exit(1)
if scenario.get("item"):
    emit(type="item.completed", item=scenario["item"])
text = scenario.get("text", "PONG")
if scenario.get("tool"):
    url = config["mcp_servers.castellan"].split('url="')[1].split('"')[0]
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": scenario["tool"]}).encode()
    raw = urllib.request.urlopen(urllib.request.Request(url, body, {"Authorization": "Bearer " + os.environ["CASTELLAN_RUN_TOKEN"], "Content-Type": "application/json",
                                                                 "Accept": "application/json, text/event-stream"})).read().decode()
    text = json.loads(next((ln[6:] for ln in raw.splitlines() if ln.startswith("data: ")), raw))["result"]["content"][0]["text"]
emit(type="item.completed", item={"id": "item_1", "type": "agent_message", "text": text})
emit(type="turn.completed", usage={"input_tokens": 20, "cached_input_tokens": 8, "output_tokens": 10, "reasoning_output_tokens": 0})

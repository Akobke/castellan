"""`castellan verify`: does this version really work? Used after updates and by hand. Changes nothing, costs nothing, posts nothing.

The chat check runs in a process of its own with an empty temporary home folder, so it cannot reach the real database, configuration,
credentials or Discord. A stand-in plays the model. The message takes the same way as a real one, including the lookup of an earlier
conversation on the same subject.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path

from . import container
from .surface import PLATFORMS

SOURCE = Path(__file__).resolve().parent.parent
KEPT = ("conversations", "messages", "projects", "decisions")  # nothing in the program deletes these
Result = tuple[str, bool, str]


def counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(path)
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in KEPT}
    finally:
        conn.close()


def commit(ref: str = "HEAD") -> str:
    if container.inside():
        return container.commit()
    done = subprocess.run(["git", "rev-parse", ref], cwd=SOURCE, capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 else ""


def pulse(cfg) -> dict | None:
    """What the running agent last wrote about itself, or None when it is not running."""
    try:
        state = json.loads((cfg.home / "run" / "status.json").read_text())
        os.kill(state["pid"], 0)
        return state
    except (OSError, ValueError, KeyError):
        return None


# Checks
def database(cfg) -> Result:
    from .db import MIGRATIONS

    try:
        conn = sqlite3.connect(cfg.db_path)
        try:
            state = conn.execute("PRAGMA integrity_check").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()
        now = counts(cfg.db_path)
    except sqlite3.Error as exc:
        return "Database", False, str(exc)
    if state != "ok" or version != len(MIGRATIONS):
        return "Database", False, f"integrity: {state}, schema v{version}, expected v{len(MIGRATIONS)}"
    try:
        before = json.loads((cfg.home / "run" / "update.json").read_text()).get("counts", {})
    except (OSError, ValueError):
        before = {}
    if lost := [f"{t}: {n} before, {now[t]} now" for t, n in before.items() if now.get(t, 0) < n]:
        return "Database", False, "rows are missing: " + "; ".join(lost)
    return "Database", True, f"integrity ok, schema v{version}, {now['messages']} messages in {now['conversations']} conversations"


def configuration(cfg) -> Result:
    return "Configuration", not cfg.problems, "; ".join(f"{p['file']}: {p['message']}" for p in cfg.problems) or "valid"


def chat(timeout: float = 90) -> Result:
    with tempfile.TemporaryDirectory(prefix="castellan-check-", ignore_cleanup_errors=True) as tmp:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TMPDIR", "TZ")}
        env |= {"HOME": tmp, "CASTELLAN_HOME": f"{tmp}/castellan", "PYTHONPATH": str(SOURCE)}
        try:
            done = subprocess.run([sys.executable, "-P", "-m", "castellan.verify"], env=env, cwd=tmp, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return "Chat", False, f"the test message got no answer within {timeout:.0f} seconds"
    last = (done.stdout.strip().splitlines() or ["no output"])[-1][-500:]
    return "Chat", done.returncode == 0, last


def service(cfg, wait: float = 0) -> Result:
    """The process that runs is the code that is installed."""
    until, installed = time.time() + wait, commit()
    while True:
        state = pulse(cfg)
        if state and state["commit"] == installed:
            return "Service", True, f"running {installed[:7] or 'this version'}"
        if time.time() >= until:
            return "Service", False, f"it runs {state['commit'][:7]}, but {installed[:7]} is installed" if state else "not running"
        time.sleep(0.5)


def platform_state(state: dict | None, name: str) -> dict:
    """One chat platform as the running agent wrote it down. Earlier versions wrote only about Discord."""
    old = {"state": state["discord"], "connected": state["discord_connected"]} if state and name == "discord" else None
    return (state or {}).get("platforms", {}).get(name) or old or {"state": "not started" if state else "the agent is not running", "connected": False}


def connected(cfg, state: dict) -> bool:
    """Every chat platform that is set up is connected."""
    return all(platform_state(state, name)["connected"] for name, (_, ready) in PLATFORMS.items() if ready(cfg))


def platform(cfg, name: str, wait: float = 0) -> Result:
    label, ready = PLATFORMS[name]
    if not ready(cfg):
        return label, True, "not configured"
    until = time.time() + wait
    while True:
        found = platform_state(pulse(cfg), name)
        if found["connected"] or time.time() >= until:
            return label, found["connected"], found["state"]
        time.sleep(0.5)


def discord(cfg, wait: float = 0) -> Result:
    return platform(cfg, "discord", wait)


def run(cfg, stage: str = "all", wait: float = 0, chat_optional: bool = False) -> int:
    """stage: code (before the first start), stopped (without a running agent) or all."""
    checks = [chat] if stage == "code" else [lambda: configuration(cfg), lambda: database(cfg)]
    if stage == "all":
        checks += [lambda: service(cfg, wait), *(partial(platform, cfg, name, wait) for name in PLATFORMS)]
    if stage != "code":
        checks.append(chat)
    good = True
    for check in checks:
        name, ok, detail = check()
        optional = chat_optional and name in [label for label, _ in PLATFORMS.values()]
        print(f"{'ok      ' if ok else 'warning ' if optional else 'FAILED  '} {name}: {detail}", flush=True)
        good = good and (ok or optional)
    return 0 if good else 1


# The chat check itself, inside the temporary home
async def _talk() -> str:
    from .app import App
    from .providers.base import STRUCTURED, TEXT, TOOLS, AgentResult, Health, ModelInfo, Provider

    seen: list[str] = []

    class StandIn(Provider):
        name, billing = "claude", "subscription"

        async def health(self):
            return Health(True, "stand-in")

        async def models(self):
            return [ModelInfo("claude", m, {TEXT, TOOLS, STRUCTURED}) for m in ("default", "haiku")]

        async def run_agent(self, req):
            seen.append(req.messages[-1]["content"])
            return AgentResult("The lighthouse answers.")

    app = App.create(providers={"claude": StandIn()})
    app.configure({"limits.min_free_memory_mb": 0, "conversations.recall_limit": 3}, "verify")
    await app.start(interfaces=False)
    try:
        subject = "lighthouse generator maintenance"
        old = app.conversations.open("dashboard", "earlier", "Generator", "dashboard", "owner")
        app.conversations.message(old, "user", subject)
        app.db.update("conversations", {"id": old["id"]}, summary="The generator was serviced in spring.")
        conv = app.conversation("dashboard", "owner")
        task = app.receive(conv, subject)
        until = time.time() + 45
        while (task := app.orchestrator.get(task["id"]))["state"] not in ("completed", "failed"):
            if time.time() > until:
                raise RuntimeError(f"the test message is still {task['state']}: {task['error']}")
            await asyncio.sleep(0.05)
        if task["state"] != "completed":
            raise RuntimeError(f"the test message failed: {task['error']}")
        if task["result"] != "The lighthouse answers.":
            raise RuntimeError("the answer did not arrive unchanged")
        if not any(old["id"] in text for text in seen):
            raise RuntimeError("the related earlier conversation did not reach the model")
        related = json.loads(app.db.scalar("SELECT related FROM conversations WHERE id=?", (conv["id"],)))
        if related != [old["id"]]:
            raise RuntimeError(f"the list of related conversations is wrong: {related!r}")
    finally:
        await app.stop()
    return "a test message was answered, with a related earlier conversation"


if __name__ == "__main__":
    try:
        print(asyncio.run(_talk()))
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}".replace("\n", " "))
        sys.exit(1)

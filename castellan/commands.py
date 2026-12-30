"""Owner commands as text, shared by Discord and any future chat channel."""
from __future__ import annotations

import json
import time

import psutil

from . import __version__

HELP = """**Talk to me** in a DM, by mentioning me, or in a configured channel. Long work runs as background tasks.

`/task` start a task, or inspect or answer one · `/tasks` list · `/cancel` `/pause` `/resume`
`/model` `auto`, `claude`, `ollama/<model>`, `openrouter/<model>` · `/models` list
`/agents` running agents · `/memory` search · `/skills` · `/tools` · `/heartbeat`
`/status` · `/logs` · `/new` forget this conversation's history · `/restart`"""
ICONS = {"completed": "✅", "failed": "❌", "cancelled": "⏹️", "waiting": "⏸️", "pending": "🕓", "planning": "📝", "running": "▶️", "delegated": "👥"}


def ago(ts: float | None) -> str:
    if not ts:
        return "never"
    seconds = max(0, time.time() - ts)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds / size:.0f}{unit} ago"
    return "just now"


class Commands:
    def __init__(self, app):
        self.app = app

    def help(self) -> str:
        return HELP

    async def status(self) -> str:
        app = self.app
        health = await app.router.health_all()
        counts = {r["state"]: r["n"] for r in app.db.all("SELECT state, COUNT(*) n FROM tasks WHERE kind<>'chat' GROUP BY state")}
        active = sum(counts.get(s, 0) for s in ("pending", "planning", "running", "delegated", "waiting"))
        lines = [f"**{app.cfg.get('agent.name')} {__version__}**, up since <t:{int(app.started)}:R>",
                 f"Model: `{app.cfg.get('routing.override')}` · Tasks: {active} active, {counts.get('completed', 0)} completed, {counts.get('failed', 0)} failed",
                 f"CPU {psutil.cpu_percent():.0f}% · RAM {psutil.virtual_memory().percent:.0f}% · Disk {psutil.disk_usage(str(app.cfg.home)).percent:.0f}%"]
        lines += [f"{'🟢' if h.ok else '⚪' if h.kind == 'disabled' else '🔴'} {n}: {h.detail}" for n, h in health.items()]
        return "\n".join(lines)

    def tasks(self, state: str = "") -> str:
        rows = self.app.orchestrator.listing(states=(state,) if state else (), kinds=("task", "scheduled", "maintenance", "heartbeat"), limit=15)
        return "\n".join(f"{ICONS[t['state']]} `{t['id']}` {t['title'][:80]}{' (' + t['wait_reason'] + ')' if t['wait_reason'] else ''} · {ago(t['updated'])}"
                         for t in rows) or "No tasks yet."

    def task(self, ident: str) -> str:
        t = self.app.orchestrator.get(ident)
        lines = [f"{ICONS[t['state']]} **{t['title']}** `{t['id']}`", f"{t['state']}{' · ' + t['wait_reason'] if t['wait_reason'] else ''} · {t['model_used'] or 'no model yet'} · {ago(t['updated'])}"]
        marks = {"done": "☑", "in_progress": "▶", "dropped": "✖"}
        lines += [f"{marks.get(s['status'], '☐')} {s['title']}" for s in t["plan"].get("steps", [])]
        if t["question"]:
            lines.append(f"❓ {t['question']}")
        if t["error"]:
            lines.append(f"Error: {t['error'][:600]}")
        if t["result"]:
            lines.append(t["result"][:1200])
        return "\n".join(lines)

    def control(self, action: str, ident: str, actor: str) -> str:
        t = getattr(self.app.orchestrator, action)(ident, actor)
        return f"`{ident}` is being {'cancelled' if action == 'cancel' else 'paused'}." if action != "resume" and ident in self.app.orchestrator._active \
            else f"`{ident}` is {t['state']}."

    def agents(self) -> str:
        rows = self.app.db.all("SELECT * FROM tasks WHERE state IN ('planning','running','delegated') ORDER BY root_id, depth")
        return "\n".join(f"{'  ' * t['depth']}{ICONS[t['state']]} **{t['role']}** `{t['id']}` {t['title'][:70]} · {t['model_used'] or 'selecting model'}" for t in rows) or "No agents are running."

    def model(self, ref: str, actor: str) -> str:
        if not ref:
            return f"Current selection: `{self.app.cfg.get('routing.override')}`"
        return f"Model selection is now `{self.app.set_model(ref.strip(), actor)}`. Work the model cannot do still goes to a capable one."

    async def models(self) -> str:
        models = await self.app.router.models()
        lines, shown = [], {}
        for m in models:
            shown[m.provider] = shown.get(m.provider, 0) + 1
            if shown[m.provider] <= 12:
                lines.append(f"`{m.ref}` {', '.join(sorted(m.capabilities))}{' 💲' if m.paid else ''}")
        lines += [f"…and {n - 12} more from {p} (see the dashboard)" for p, n in shown.items() if n > 12]
        return "\n".join(lines) or "No models are available. Check /status."

    async def memory(self, query: str = "") -> str:
        if query:
            rows = await self.app.memory.search(query, 8, touch=False)
        else:
            rows, total = self.app.memory.listing(limit=8)
            if rows:
                return f"{total} memories. Most recent:\n" + "\n".join(f"`{m['id']}` ({m['kind']}) {m['content'][:150]}" for m in rows)
        return "\n".join(f"`{m['id']}` ({m['kind']}) {m['content'][:200]}" for m in rows) or "Nothing found."

    def skills(self) -> str:
        return "\n".join(f"{'🟢' if s['enabled'] else '⚪'} **{s['name']}** v{s['version']}: {s['description'][:100]}" for s in self.app.skills.listing()) or "No skills."

    def tools(self) -> str:
        groups: dict[str, list[str]] = {}
        for t in self.app.registry.tools.values():
            groups.setdefault(t.group, []).append(f"`{t.name}`")
        return "\n".join(f"**{g}**: {' '.join(names)}" for g, names in groups.items())

    async def heartbeat(self, run: bool = False) -> str:
        report = await self.app.heartbeat.beat(force_wake=True) if run else self.app.heartbeat.last or self.app.db.setting("heartbeat.last")
        if not report:
            return "No heartbeat yet."
        return f"Last beat {ago(report['at'])}. Wake-up: {report['wake']}.\n```json\n{json.dumps(report, indent=1, default=str)[:1500]}\n```"

    def logs(self, count: int = 15, errors: bool = False) -> str:
        lines = read_logs(self.app.cfg.home / "logs" / "castellan.jsonl", 400)
        rows = [e for e in lines if not errors or e.get("level") in ("error", "warning")][-min(count, 40):]
        return "```\n" + "\n".join(f"{e['ts'][11:19]} {e['level'][:4]} {e['logger']}: {e['msg'][:120]}" for e in rows)[-1800:].replace("```", "'''") + "\n```"


def read_logs(path, count: int) -> list[dict]:
    if not path.exists():
        return []
    with open(path, "rb") as handle:
        handle.seek(0, 2)
        handle.seek(max(0, handle.tell() - 2_000_000))
        raw = handle.read().decode(errors="replace").splitlines()[-count:]
    out = []
    for line in raw:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out

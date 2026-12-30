"""Commands as text, shared by every chat platform. Each one takes the person who asked and checks what they may do."""
from __future__ import annotations

import json
import time
from pathlib import Path

import psutil

from . import __version__
from .access import OWNER, Principal
from .providers.base import LABELS
from .config import ConfigError
from .conversations import bullets, when
from .tools import workspace

HELP = """**Talk to me** by mentioning me, by replying to me, or in one of my threads. The owner can also write to me directly. Long work runs in the background and reports in its own thread.

**Work** `/task` start, inspect or answer · `/tasks` · `/task-pause` `/task-resume` `/task-cancel` `/task-priority` · `/queue`
**Conversations** `/conversation` record and sharing · `/conversations` · `/recall` search · `/summarize` · `/new-thread` · `/archive` · `/export` · `/bookmark` · `/new` start over
**Projects** `/projects` · `/project` overview and handoff · `/decisions`
**Models** `/model` · `/models`"""
OWNER_HELP = """
**Owner** `/status` `/system` `/usage` `/providers` `/routing` · `/agents` `/agent-status` · `/new-channel` `/setup` · `/memory` `/skills` `/tools` · `/digest` `/notifications` · `/approvals`
`/provider-set` `/provider-enable-api` `/provider-disable-api` · `/config` · `/heartbeat` `/logs` `/restart`"""
ICONS = {"completed": "✅", "failed": "❌", "cancelled": "⏹️", "waiting": "⏸️", "pending": "🕓", "planning": "📝", "running": "▶️", "delegated": "👥"}
KINDS = ("task", "scheduled", "maintenance", "heartbeat")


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
        self.app, self.cfg, self.db = app, app.cfg, app.db

    def _owner(self, who: Principal, what: str) -> None:
        self.app.access.require_owner(who, what)

    def help(self, who: Principal) -> str:
        return HELP + (OWNER_HELP if who.owner else "")

    # State
    async def status(self, who: Principal) -> str:
        app = self.app
        if not who.owner:
            mine = {r["state"]: r["n"] for r in self.db.all("SELECT state, COUNT(*) n FROM tasks WHERE kind<>'chat' AND parent_id IS NULL AND creator=? GROUP BY state", (who.key,))}
            return f"**{self.cfg.get('agent.name')}** is running.\nYour tasks: " + (", ".join(f"{n} {s}" for s, n in mine.items()) or "none yet")
        health = await app.router.health_all()
        counts = {r["state"]: r["n"] for r in self.db.all("SELECT state, COUNT(*) n FROM tasks WHERE kind<>'chat' AND parent_id IS NULL GROUP BY state")}
        active = sum(counts.get(s, 0) for s in ("pending", "planning", "running", "delegated", "waiting"))
        lines = [f"**{self.cfg.get('agent.name')} {__version__}**, up since <t:{int(app.started)}:R>",
                 f"Model: `{self.cfg.get('routing.default')}` · Tasks: {active} active, {counts.get('completed', 0)} completed, {counts.get('failed', 0)} failed"]
        lines += [f"{'🟢' if h.ok else '⚪' if h.kind == 'disabled' else '🔴'} {n}: {h.detail}" for n, h in health.items()]
        if waiting := len(app.approvals.listing()):
            lines.append(f"⚠️ {waiting} approval{'s' if waiting > 1 else ''} waiting: `/approvals`")
        if self.cfg.problems:
            lines.append("⚠️ Configuration problems: `/config` with action validate")
        return "\n".join(lines)

    def system(self, who: Principal) -> str:
        self._owner(who, "see the host's state")
        memory, disk = psutil.virtual_memory(), psutil.disk_usage(str(self.cfg.home))
        parts = [f"{'🟢' if ok else '🔴'} {name}" for name, ok in self.app.component_status().items()]
        return (f"CPU {psutil.cpu_percent():.0f}% of {psutil.cpu_count()} cores · load {psutil.getloadavg()[0]:.1f}\n"
                f"RAM {memory.percent:.0f}% of {memory.total / 2**30:.0f} GB · disk {disk.percent:.0f}% of {disk.total / 2**30:.0f} GB\n"
                f"Host up since <t:{int(psutil.boot_time())}:R>, agent since <t:{int(self.app.started)}:R>\n"
                f"Database {self.cfg.db_path.stat().st_size / 2**20:.1f} MB · Python process {psutil.Process().memory_info().rss / 2**20:.0f} MB\n" + " · ".join(parts))

    # Tasks
    def tasks(self, who: Principal, state: str = "") -> str:
        rows = self.app.orchestrator.listing(states=(state,) if state else (), kinds=KINDS, limit=15, creator="" if who.owner else who.key)
        return "\n".join(f"{ICONS[t['state']]} `{t['id']}` {t['title'][:80]}{' (' + t['wait_reason'] + ')' if t['wait_reason'] else ''} · {ago(t['updated'])}"
                         for t in rows) or "No tasks yet."

    def board(self, creator: str = "", limit: int = 8) -> str:
        """The task board: every recent task in one of six columns."""
        rows = self.app.orchestrator.listing(kinds=("task", "scheduled"), limit=200, creator=creator)
        rows = [t for t in rows if t["state"] not in ("completed", "failed", "cancelled") or (t["finished"] or 0) > time.time() - 3 * 86400]
        columns = {"Backlog": lambda t: t["state"] == "pending" and t["depends_on"] != "[]", "Planned": lambda t: t["state"] == "pending" and t["depends_on"] == "[]",
                   "In progress": lambda t: t["state"] in ("planning", "running", "delegated"), "Blocked": lambda t: t["state"] == "waiting",
                   "Completed": lambda t: t["state"] == "completed", "Failed": lambda t: t["state"] == "failed"}
        out = []
        for name, fits in columns.items():
            part = [t for t in rows if fits(t)]
            lines = [f"`{t['id']}` {t['title'][:70]}{' · ' + t['wait_reason'].replace('_', ' ') if t['wait_reason'] else ''}" for t in part[:limit]]
            out.append(f"**{name}** ({len(part)})\n" + "\n".join(lines) if lines else f"**{name}** (0)")
        return "\n".join(out)

    def task(self, who: Principal, ident: str) -> str:
        t = self.app.orchestrator.own(who, ident)
        lines = [f"{ICONS[t['state']]} **{t['title']}** `{t['id']}`",
                 f"{t['state']}{' · ' + t['wait_reason'] if t['wait_reason'] else ''} · priority {t['priority']} · {t['model_used'] or 'no model yet'} · {ago(t['updated'])}"]
        marks = {"done": "☑", "in_progress": "▶", "dropped": "✖"}
        lines += [f"{marks.get(s['status'], '☐')} {s['title']}" for s in t["plan"].get("steps", [])]
        for c in self.db.all("SELECT * FROM tasks WHERE parent_id=? ORDER BY created", (ident,)):
            lines.append(f"{ICONS[c['state']]} {c['role']} `{c['id']}`: {c['title'][:80]} · {c['model_used'] or 'selecting model'}{' · ' + c['error'][:120] if c['error'] else ''}")
        if t["question"]:
            lines.append(f"❓ {t['question']}")
        if t["error"]:
            lines.append(f"Error: {t['error'][:600]}")
        if t["result"]:
            lines.append(t["result"][:1200])
        return "\n".join(lines)

    def control(self, who: Principal, action: str, ident: str, actor: str) -> str:
        orch = self.app.orchestrator
        orch.own(who, ident, control=True)
        t = getattr(orch, action)(ident, actor)
        return f"`{ident}` is being {'cancelled' if action == 'cancel' else 'paused'}." if action != "resume" and ident in orch._active else f"`{ident}` is {t['state']}."

    def priority(self, who: Principal, ident: str, value: int, actor: str) -> str:
        self._owner(who, "change priorities")
        self.app.orchestrator.prioritize(ident, value, actor)
        return f"`{ident}` now has priority {value} (2 runs first, 9 last)."

    def answer(self, who: Principal, ident: str, text: str, actor: str) -> str:
        self.app.orchestrator.own(who, ident, control=True)
        self.app.orchestrator.answer(ident, text, actor)
        return f"Answer passed to `{ident}`."

    def queue(self, who: Principal) -> str:
        rows = [t for t in self.app.orchestrator.queue() if who.owner or t["creator"] == who.key]
        out = []
        for i, t in enumerate(rows[:20], 1):
            note = t["state"]
            if t["state"] == "waiting":
                since = f", since <t:{int(t['waiting_since'])}:R>" if t["waiting_since"] else ""
                next_try = f", limit resets <t:{int(t['reset_at'])}:R>" if t["reset_at"] else f", next try <t:{int(t['wake_at'])}:R>" if t["wake_at"] else ""
                note = f"waiting: {t['wait_reason'].replace('_', ' ')}{since}{next_try}"
            elif t["depends_on"] != "[]" and t["state"] == "pending":
                note = f"after {', '.join(json.loads(t['depends_on']))}"
            out.append(f"{i}. {ICONS[t['state']]} `{t['id']}` {t['title'][:70]} · priority {t['priority']} · {note}")
        return "\n".join(out) or "The queue is empty."

    def agents(self, who: Principal, ident: str = "") -> str:
        """Running agents, or everything about one of them (by task ID or agent name)."""
        if ident and ident in self.cfg.agents:
            self._owner(who, "see agent definitions")
            a = self.cfg.agents[ident]
            runs = self.db.one("SELECT COUNT(*) n, SUM(state='completed') ok FROM tasks WHERE role=? AND created>?", (ident, time.time() - 30 * 86400))
            return (f"**{ident}**: {a['description']}\nModel: {a['model'] or 'by routing policy'} · tools: {', '.join(a['tools'])}\n"
                    f"Last 30 days: {runs['n']} runs, {runs['ok'] or 0} completed\nFile: `agents/{ident}.yaml`")
        if ident:
            text = self.task(who, ident)
            calls = self.db.all("SELECT tool, ok, substr(args,1,120) args, created FROM tool_calls WHERE task_id=? ORDER BY id DESC LIMIT 6", (ident,)) if who.owner else []
            return text + ("\n**Latest actions**\n" + "\n".join(f"{'✓' if c['ok'] else '✗'} {c['tool']} `{c['args'].replace('`', '')}` {ago(c['created'])}" for c in calls) if calls else "")
        rows = self.db.all("SELECT * FROM tasks WHERE state IN ('planning','running','delegated') ORDER BY root_id, depth")
        rows = [r for r in rows if who.owner or r["creator"] == who.key]
        return "\n".join(f"{'  ' * t['depth']}{ICONS[t['state']]} **{t['role']}** `{t['id']}` {t['title'][:70]} · {t['model_used'] or 'selecting model'}" for t in rows) or "No agents are running."

    def page(self, kind: str) -> str:
        """The content of a live page in an owner-only channel."""
        now = f"\n-# Updated <t:{int(time.time() // 60 * 60)}:t>"
        if kind == "status":
            return self.system(OWNER) + now
        if kind == "board":
            return self.board(limit=6)
        if kind == "jobs":
            return "\n".join(f"{'🟢' if j['enabled'] else '⚪'} **{j['name']}**" + (f" next <t:{int(j['next_run'])}:R>" if j["enabled"] and j["next_run"] else "")
                             + (f" · last: {j['last_status']}" if j["last_status"] else "") for j in self.app.scheduler.listing()) or "Nothing is scheduled."
        if kind == "agents":
            return self.agents(OWNER)
        rows = self.db.all("SELECT id, role, title, state, COALESCE(NULLIF(result,''), error) text FROM tasks WHERE kind='subagent' AND finished IS NOT NULL ORDER BY finished DESC LIMIT 8")
        return "\n".join(f"{ICONS[r['state']]} **{r['role']}** `{r['id']}` {r['title'][:80]}\n> {(r['text'] or '')[:300]}".replace("\n\n", " ") for r in rows) or "No reports yet."

    # Models and providers
    def model(self, who: Principal, conv: dict | None, ref: str, actor: str, scope: str = "conversation", hours: float = 0) -> str:
        chain = self.app.overrides.chain("routing.default", conversation=conv)
        if not ref:
            lines = [f"In use here: `{chain[0]['value']}`, from {chain[0]['level']}."]
            lines += [f"Not used: `{c['value']}` from {c['level']}" for c in chain[1:]]
            last = self.db.one("SELECT h.provider, h.model, h.reason FROM routing_history h JOIN tasks t ON t.id=h.task_id WHERE t.conversation_id=? ORDER BY h.id DESC LIMIT 1",
                               (conv["id"],)) if conv else None
            if last:
                lines.append(f"Last answer: `{last['provider']}/{last['model']}` ({last['reason']})")
            return "\n".join(lines) + "\n`auto` lets the routing policies decide."
        if scope == "global":
            where = "global"
        elif scope == "project":
            if not conv or not conv["project_id"]:
                raise ValueError("this conversation belongs to no project")
            where = f"project:{self.app.projects.allowed(who, conv['project_id'], edit=True)['id']}"
        else:
            if not conv:
                raise ValueError("there is no conversation here")
            if not who.owner and conv["creator"] != who.key:
                raise ValueError("only the person who started this conversation can change its model")
            where = f"conversation:{conv['id']}"
        ref = self.app.set_model(ref, actor, who, where, hours * 3600 if hours else None)
        span = f" for {hours:g} hours" if hours else ""
        return f"`{ref}` is now used for {'everything without its own choice' if scope == 'global' else f'this {scope}'}{span}. Work it cannot do still goes to a capable model."

    async def models(self, who: Principal) -> str:
        lines, shown = [], {}
        for m in await self.app.router.models():
            if self.app.access.provider(who, m.provider):
                continue
            shown[m.provider] = shown.get(m.provider, 0) + 1
            if shown[m.provider] <= 12:
                lines.append(f"`{m.ref}` {', '.join(sorted(m.capabilities))}{' 💲' if m.paid else ''}")
        lines += [f"…and {n - 12} more from {p}" + (" (see the dashboard)" if who.owner else "") for p, n in shown.items() if n > 12]
        return "\n".join(lines) or "No models are available."

    async def providers(self, who: Principal) -> str:
        self._owner(who, "see providers")
        billing = {"subscription": "your plan", "local": "free, local", "metered": "paid per use"}
        out = []
        for name, h in (await self.app.router.health_all(fresh=True)).items():
            reset = f", resets <t:{int(h.reset_at)}:R>" if h.reset_at else ", reset time unknown" if h.kind == "rate_limited" else ""
            out.append(f"{'🟢' if h.ok else '⚪' if h.kind == 'disabled' else '🔴'} **{name}** ({billing[self.app.providers[name].billing]}): {h.detail}{reset}")
        return "\n".join(out)

    def usage(self, who: Principal) -> str:
        """Only numbers we measured or a provider reported."""
        self._owner(who, "see usage")
        rows = self.db.all("SELECT provider, billing, COUNT(*) n, SUM(input_tokens) i, SUM(output_tokens) o, SUM(cost_usd) c FROM routing_history WHERE created>? GROUP BY provider, billing",
                           (time.time() - 30 * 86400,))
        out = ["**Last 30 days**"]
        for r in rows:
            cost = f" · ${r['c'] or 0:.2f}" if r["billing"] == "metered" else " · included in your plan" if r["billing"] == "subscription" else ""
            out.append(f"{r['provider']}: {r['n']} runs · {r['i'] or 0:,} tokens in, {r['o'] or 0:,} out{cost}")
        for name in ("claude", "chatgpt"):
            provider = self.app.providers.get(name)
            if not provider or not self.cfg.get(f"{name}.enabled"):
                continue
            reported = provider.plan_usage()
            for w in reported:
                share = "no share reported" if w["percent"] is None else f"{w['percent']:.0f}% used"
                reset = f", resets <t:{int(w['resets_at'])}:R>" if w["resets_at"] else ""
                out.append(f"{LABELS[name]} plan, {w['window'] or 'limit'}: {share}{reset} (reported {ago(w['seen'])})")
            if not reported:
                out.append(f"{LABELS[name]} plan: no limits reported since the last start.")
        for name in ("openrouter", "anthropic"):
            provider = self.app.providers.get(name)
            if hasattr(provider, "spent"):
                spent, get = provider.spent(), self.cfg.get
                out.append(f"{name}: ${spent['day']:.2f} of ${get(name + '.daily_limit_usd'):.2f} today, ${spent['month']:.2f} of ${get(name + '.monthly_limit_usd'):.2f} this month")
        return "\n".join(out)

    def routing(self, who: Principal) -> str:
        self._owner(who, "see routing")
        out = [f"Global choice: `{self.cfg.get('routing.default')}` ({self.cfg.source('routing.default')})"]
        out += [f"**{kind}**: {' → '.join(refs)}" for kind, refs in self.cfg.get("routing.policies").items()]
        out.append(f"May move to another provider at a usage limit: {', '.join(self.cfg.get('routing.fallback_categories')) or 'nothing'}")
        for o in self.app.overrides.listing():
            if o["path"] == "routing.default" and (not o["expires"] or o["expires"] > time.time()):
                out.append(f"Override {o['scope']}: `{o['value']}`" + (f" until <t:{int(o['expires'])}:f>" if o["expires"] else ""))
        return "\n".join(out)

    # Conversations and projects
    def conversation(self, who: Principal, conv: dict, visibility: str = "", progress: str = "", project: str = "") -> str:
        if (visibility or progress or project) and not who.owner and conv["creator"] != who.key:
            raise ValueError("only the owner or the person who started this conversation can change it")
        if project:
            self.app.projects.assign(self.app.projects.allowed(who, project, edit=True), conv)
        if visibility:
            conv = self.app.conversations.share(who, conv, visibility)
        if progress:
            self.app.overrides.set(f"conversation:{conv['id']}", "notifications.progress", progress, who.key)
        return self.app.conversations.render(self.app.conversations.get(conv["id"]))

    def conversations(self, who: Principal, private: bool, status: str = "") -> str:
        rows = self.app.conversations.listing(who, status, 20, private)
        return "\n".join(f"`{c['id']}` {c['title'] or 'Untitled'} · {c['kind']}{'' if c['status'] == 'active' else ', ' + c['status']} · {ago(c['updated'])} {c['url']}" for c in rows) or "No conversations yet."

    async def recall(self, who: Principal, private: bool, query: str) -> str:
        found = await self.app.conversations.search(who, query, 6, private)
        out = [f"**{c['title'] or 'Untitled'}** `{c['id']}` · {when(c['updated'])[:10]} {c['url']}\n{(c['summary'] or c['snippet'])[:300]}" for c in found]
        memories = await self.app.memory.search(query, 4, touch=False, scopes=self.app.access.memory_scopes(who, private))
        if memories:
            out.append("**Memory**\n" + bullets(m["content"][:200] for m in memories))
        return "\n\n".join(out) or "Nothing found."

    async def summarize(self, who: Principal, private: bool, conv: dict, ident: str = "") -> str:
        if ident:
            conv = self.app.conversations.allowed(who, ident)
            if not private and conv["visibility"] == "private" and who.owner:
                raise ValueError("that conversation is private; ask again in a direct message")
        conv = await self.app.conversations.summarize(conv)
        return f"**{conv['title'] or 'This conversation'}**\n{conv['summary'] or 'There is nothing to summarize yet.'}" + (
            f"\n\n**Open questions**\n{bullets(conv['questions'])}" if conv["questions"] else "")

    async def archive(self, who: Principal, conv: dict, actor: str) -> str:
        if not who.owner and conv["creator"] != who.key:
            raise ValueError("only the owner or the person who started this conversation can archive it")
        return await workspace.archive_conversation(self.app, conv["id"], actor)

    def projects(self, who: Principal, private: bool) -> str:
        return "\n".join(f"`{p['id']}` **{p['name']}** ({p['status']}, {p['visibility']}) · {p['open_tasks']} open tasks · {(p['state'] or p['purpose'])[:120]}"
                         for p in self.app.projects.listing(who, private)) or "No projects yet. `/new-channel` with kind project creates one."

    async def project(self, who: Principal, private: bool, ref: str, refresh: bool = False) -> str:
        found = self.app.projects.allowed(who, ref, edit=refresh)
        if not private and found["visibility"] != "shared":
            raise ValueError("that project is private; ask again in a direct message")
        return self.app.projects.render(await self.app.projects.summarize(found) if refresh else found)

    def decisions(self, who: Principal, private: bool, query: str = "") -> str:
        rows = self.app.conversations.decisions(who, private, query=query, limit=20)
        return "\n".join(f"{when(d['created'])[:10]} {d['content']}{' (' + d['reason'] + ')' if d['reason'] else ''}" for d in rows) or "No decisions recorded."

    def bookmark(self, who: Principal, conv: dict, note: str, link: str = "") -> str:
        if note:
            self.app.conversations.bookmark(who, conv, note, link)
            return "Bookmarked."
        return "\n".join(f"{b['note']} {b['link']} · {b['conversation'] or b['conversation_id']}" for b in self.app.conversations.bookmarks(who)) or "No bookmarks."

    def export(self, who: Principal, private: bool, conv: dict, project: str = "", fmt: str = "md") -> Path:
        """Write an export file and return its path."""
        if project:
            found = self.app.projects.allowed(who, project, edit=True)
            if not private and found["visibility"] != "shared":
                raise ValueError("that project is private; ask again in a direct message")
            name, text = found["slug"], self.app.projects.export(found, fmt)
        else:
            name, text = conv["id"], self.app.conversations.export(conv, fmt)
        path = self.cfg.dir("artifacts") / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.{fmt}"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        self.db.audit(who.key, "export", path.name)
        return path

    # Owner tools
    async def memory(self, who: Principal, private: bool, query: str = "") -> str:
        scopes = self.app.access.memory_scopes(who, private)
        rows = await self.app.memory.search(query, 8, touch=False, scopes=scopes) if query else self.app.memory.listing(limit=8, scopes=scopes)[0]
        return "\n".join(f"`{m['id']}` ({m['kind']}{'' if m['scope'] in ('owner', who.key) else ', ' + m['scope']}) {m['content'][:200]}" for m in rows) or "Nothing found."

    def skills(self, who: Principal) -> str:
        self._owner(who, "see skills")
        return "\n".join(f"{'🟢' if s['enabled'] else '⚪'} **{s['name']}** v{s['version']}: {s['description'][:100]}" for s in self.app.skills.listing()) or "No skills."

    def tools(self, who: Principal) -> str:
        groups: dict[str, list[str]] = {}
        for t in self.app.registry.tools.values():
            if self.app.access.tool(who, t):
                groups.setdefault(t.group, []).append(f"`{t.name}`")
        return "\n".join(f"**{g}**: {' '.join(names)}" for g, names in groups.items())

    def notifications(self, who: Principal, minimum: str = "", quiet: str = "", progress: str = "", digest: str = "") -> str:
        self._owner(who, "change notifications")
        changes: dict = {k: v for k, v in (("notifications.min_severity", minimum), ("notifications.progress", progress)) if v}
        if quiet:
            changes["notifications.quiet_hours"] = "" if quiet == "off" else quiet
        if digest:
            changes |= {"digest.enabled": digest != "off"} | ({"digest.time": digest} if digest != "off" else {})
        if changes:
            self.app.configure(changes, who.key)
        get = self.cfg.get
        routes = "\n".join(f"{event.replace('_', ' ')}: {', '.join(to) or 'nowhere'}" for event, to in get("notifications.routes").items())
        return (f"Minimum severity: {get('notifications.min_severity')} · quiet hours: {get('notifications.quiet_hours') or 'none'} · progress: {get('notifications.progress')} · "
                f"digest: {'at ' + get('digest.time') if get('digest.enabled') else 'off'}\n{routes}\nRoutes are set in `discord/notifications.yaml`.")

    def config(self, who: Principal, action: str = "status") -> str:
        self._owner(who, "manage the configuration")
        cfg = self.cfg
        if action == "validate":
            problems = cfg._build({f: cfg.read(f) for f in cfg.file_names()})[1]
            return "Every configuration file is valid." if not problems else "\n".join(f"`{p['file']}`: {p['message']}" for p in problems)
        if action == "reload":
            try:
                changed = self.app.reload(who.key)
            except ConfigError as exc:
                return f"Not applied, the running configuration stays. {exc}"
            return f"Applied: {', '.join(changed)}" if changed else "Nothing changed."
        if action in ("backup", "export"):
            from . import backup

            path = backup.export_config(cfg)
            self.db.audit(who.key, "config.export", path.name)
            return f"Saved `{path}`. It contains no credentials."
        rows = [d for d in cfg.describe() if d["overridden"]]
        restart = [d["path"] for d in rows if d["restart_pending"]]
        out = [f"Folder: `{cfg.config_dir}`", f"Problems: {len(cfg.problems)}", f"{len(rows)} settings differ from the defaults:"]
        out += [f"`{d['path']}` = `{json.dumps(d['value'])[:80]}` ({d['source']})" for d in rows[:25]]
        return "\n".join(out + ([f"⚠️ Restart needed for: {', '.join(restart)}"] if restart else []))

    async def heartbeat(self, who: Principal, run: bool = False) -> str:
        self._owner(who, "see the heartbeat")
        report = await self.app.heartbeat.beat(force_wake=True) if run else self.app.heartbeat.last or self.db.setting("heartbeat.last")
        if not report:
            return "No heartbeat yet."
        return f"Last beat {ago(report['at'])}. Wake-up: {report['wake']}.\n```json\n{json.dumps(report, indent=1, default=str)[:1500]}\n```"

    def logs(self, who: Principal, count: int = 15, errors: bool = False) -> str:
        self._owner(who, "read logs")
        rows = [e for e in read_logs(self.cfg.dir("logs") / "castellan.jsonl", 400) if not errors or e.get("level") in ("error", "warning")][-min(count, 40):]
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

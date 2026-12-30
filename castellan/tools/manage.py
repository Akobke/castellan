"""Tools with which the owner manages Castellan in plain words. The skill `castellan` explains them."""
from __future__ import annotations

import asyncio
import json
import platform
import time

from .. import __version__, backup, container, log, verify
from ..schema import FILES
from .registry import Registry, ToolResult, params
from .workspace import PROTECTED

WHAT = ["status", "settings", "files", "file", "problems", "models", "backups"]


def _day(stamp: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))


def refused(ctx, change: bool = True) -> ToolResult | None:
    """Management is for the owner, in private, and never on the word of a web page."""
    if not ctx.who.owner or not ctx.private:
        return ToolResult("This is private to the owner. Ask in a direct message.", ok=False)
    if change and (ctx.task["kind"] != "chat" or ctx.tainted):
        return ToolResult("Changes are only possible in a conversation with the owner that has not read outside content. Start a new one, or use the dashboard.", ok=False)
    return None


def register(reg: Registry) -> None:
    @reg.tool("inspect_castellan", "settings", "Look at Castellan itself; changes nothing. what=status: version, connections, folders, anything unusual. settings: `name` is words to search for "
              "(empty: only what differs from the default). files, or file with `name`: personality, instructions and agents as text, with stored versions. problems: recent warnings. "
              "models: providers and their state. backups.",
              params(["what"], what={"type": "string", "enum": WHAT}, name="Search words, or a file name"), owner_only=True)
    async def inspect_castellan(ctx, what, name=""):
        if no := refused(ctx, change=False):
            return no
        app, cfg = ctx.app, ctx.app.cfg
        if what == "settings":
            words = name.lower().split()
            rows = [d for d in cfg.describe() if (all(w in f"{d['path']} {d['help']}".lower() for w in words) if words else d["overridden"])]
            return "\n".join(f"{d['path']} = {json.dumps(d['value'])} ({'set in ' + d['file'] if d['overridden'] else 'default'}"
                             f"{', needs a restart' if d['restart'] else ''}{', protected' if d['path'].startswith(PROTECTED) else ''}): {d['help']}"
                             + (f" One of: {', '.join(map(str, d['choices']))}." if d["choices"] else "") for d in rows) or ("No such setting" if words else "Every setting is at its default.")
        if what == "files":
            return "\n".join(f"{n}{' (changed by the owner)' if cfg.read(n) != cfg.default_text(n) else ''}" for n in cfg.file_names() if n not in FILES)
        if what == "file":
            versions = "\n".join(f"- {v['id']} ({_day(v['created'])})" for v in cfg.versions(name)[:10])
            return f"{cfg.read(name)}\n\n--- stored versions of {name}, newest first ---\n{versions or 'none'}"
        if what == "problems":
            from ..commands import read_logs

            rows = await asyncio.to_thread(read_logs, cfg.dir("logs") / "castellan.jsonl", 5000)
            rows = [r for r in rows if r.get("level") in ("warning", "error", "critical")][-30:]
            text = "".join(f"{p['file']}: {p['message']}\n" for p in cfg.problems)
            return text + "\n".join(f"{r.get('ts', '')} {r['level']} {r.get('logger', '')}: {r.get('msg', '')} {str(r.get('error', ''))[:300]}" for r in rows) or "No problems recorded."
        if what == "models":
            states = await app.router.health_all(True)
            lines = [f"{n}: {'ready' if h.ok else 'not ready'}, {app.providers[n].billing}. {h.detail}" for n, h in states.items() if n != "local"]
            return "\n".join([f"Default for everything: {cfg.get('routing.default')} (auto: the policy per kind of work, settings routing.*)", *lines])
        if what == "backups":
            files = sorted(cfg.dir("backups").glob("*.tar.gz"), reverse=True)
            return "\n".join(f"{p.name}  {p.stat().st_size / 1e6:.1f} MB  {_day(p.stat().st_mtime)}" for p in files) or "No backups yet."
        states = await app.router.health_all()
        return "\n".join([
            f"{cfg.get('agent.name')}, Castellan {__version__} ({(await asyncio.to_thread(verify.commit))[:7]}) on {platform.node()}, running since {_day(app.started)}",
            *([f"{s.label}: {s.state}" for s in app.surfaces] or ["Chat platforms: not started"]),
            "Models: " + ", ".join(f"{n} {'ready' if h.ok else 'not ready'}" for n, h in states.items() if n != "local"),
            "Outside MCP servers: " + ("; ".join(f"{m['name']} {m['state']}{', ' + m['error'] if m['error'] else ''}, {sum(bool(t['offered_as']) for t in m['tools'])} of {len(m['tools'])} tools offered"
                                                  for m in app.mcp_client.listing()) or "none"),
            f"Program: {verify.SOURCE}\nConfiguration: {cfg.config_dir}\nData: {cfg.home}\nLogs: {cfg.log_dir}",
            "Dashboard: http://{}:{}".format(*container.dashboard_address(cfg)),
            *(["Runs in a container: it looks after itself, not after the host, and only the folder /data stays. " + container.UPDATE] if container.inside() else []),
            f"Configuration problems: {len(cfg.problems)}. Waiting for approval: {len(app.approvals.listing())}. "
            f"Active memories: {app.db.scalar('SELECT COUNT(*) FROM memories WHERE status=?', ('active',))}. Backups: {len(list(cfg.dir('backups').glob('*.tar.gz')))}."])

    @reg.tool("edit_castellan_file", "settings", "Change a text file that shapes Castellan: agent/personality.md, agent/instructions.md, agents/<name>.yaml and the others that inspect_castellan lists. "
              "Give the whole new text, or a stored version to return to (`default` for the original). It is checked first and used within seconds. Read the file before you change it.",
              params(["name"], name="File name", text="The complete new content", version="A stored version, or default"), owner_only=True)
    async def edit_castellan_file(ctx, name, text="", version=""):
        if no := refused(ctx):
            return no
        cfg = ctx.app.cfg
        if name in FILES:
            return ToolResult("This file holds settings. Change them with the settings tool.", ok=False)
        if bool(text.strip()) == bool(version):
            return ToolResult("Give either text or version.", ok=False)
        if version:
            text = cfg.default_text(name) if version == "default" else cfg.version_text(name, version)
            if not text:
                return ToolResult(f"{name} has no original version", ok=False)
        actor = f"agent:{ctx.agent}"
        ctx.app._reloaded(cfg.save(name, text, actor) or [name], actor)
        return f"{name} is saved and in use. The version before is in its stored versions."

    @reg.tool("control_castellan", "settings", "backup: make a backup now and read it back. restart: restart the agent, which some settings need; running work continues afterwards.",
              params(["action"], action={"type": "string", "enum": ["backup", "restart"]}), owner_only=True, once=True)
    async def control_castellan(ctx, action):
        if no := refused(ctx):
            return no
        app, actor = ctx.app, f"agent:{ctx.agent}"
        if action == "backup":
            path = await asyncio.to_thread(backup.create, app.cfg)
            app.db.audit(actor, "backup.create", path.name)
            return f"{path}\nRead back and checked: {backup.verify(app.cfg, path)}.\nNot in it: {', '.join(backup.left_out(app.cfg, path))}, and the sign-ins of Claude Code and Codex."
        app.db.audit(actor, "restart")
        log.event(log.get("manage"), "restart requested", by=actor)
        asyncio.get_running_loop().call_later(2, lambda: app.request_stop(restart=True))
        return "Restarting in two seconds. It is back after about ten."

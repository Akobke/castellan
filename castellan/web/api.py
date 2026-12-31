"""Private dashboard API. Binds to localhost unless configured otherwise."""
from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import socket
import tarfile
import time
from pathlib import Path
from typing import Any

import psutil
import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from .. import __version__, backup, container, log
from ..access import OWNER
from ..commands import read_logs
from ..config import ConfigError
from ..mcp_client import agents_without_group
from ..schema import SECRET_NAME
from ..providers.base import LABELS, ProviderError
from ..schema import CATEGORIES
from ..tools import workspace
from .auth import COOKIE, Sessions, check_password, hash_password

logger = log.get("dashboard")
STATIC = Path(__file__).parent / "static"
OPEN_PATHS = ("/api/login", "/api/session")

def exact(value: Any) -> Any:
    """Discord IDs are larger than the integers JavaScript can hold exactly, so they are sent as text."""
    if isinstance(value, dict):
        return {k: exact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [exact(v) for v in value]
    return str(value) if isinstance(value, int) and abs(value) > 2**53 else value


def create_api(app) -> FastAPI:
    cfg, db, orch = app.cfg, app.db, app.orchestrator
    sessions = Sessions(db, cfg.get("dashboard.session_hours"))
    api = FastAPI(title="Castellan", docs_url=None, redoc_url=None, openapi_url=None)

    def host_allowed(host: str) -> bool:
        """Only accept names this server is known by, which stops DNS-rebinding pages."""
        name = host.rsplit(":", 1)[0].strip("[]").lower()
        if name in ("localhost", socket.gethostname().lower(), socket.gethostname().lower() + ".local", *cfg.get("dashboard.allowed_hosts")):
            return True
        try:
            ipaddress.ip_address(name)
            return True
        except ValueError:
            return False

    @api.middleware("http")
    async def guard(request: Request, call_next):
        if not host_allowed(request.headers.get("host", "")):
            return JSONResponse({"detail": "unknown host; add it to dashboard.allowed_hosts"}, 421)
        path = request.url.path
        if path.startswith("/api/"):
            # A custom header cannot be sent cross-site without CORS, which is never granted.
            if request.method not in ("GET", "HEAD") and request.headers.get("x-castellan") != "1":
                return JSONResponse({"detail": "missing X-Castellan header"}, 403)
            if path not in OPEN_PATHS and not sessions.valid(request.cookies.get(COOKIE, "")):
                return JSONResponse({"detail": "sign in first"}, 401)
        try:
            response = await call_next(request)
        except ConfigError as exc:
            return JSONResponse({"detail": str(exc), "problems": exc.problems}, 400)
        except (ValueError, KeyError, RuntimeError, ProviderError) as exc:
            return JSONResponse({"detail": str(exc)}, 400)
        response.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                                 "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"})
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    # Session
    @api.get("/api/session")
    async def session(request: Request):
        return {"authenticated": sessions.valid(request.cookies.get(COOKIE, "")), "configured": bool(cfg.secrets.get("DASHBOARD_PASSWORD_HASH")),
                "name": cfg.get("agent.name")}

    @api.post("/api/login")
    async def login(request: Request, response: Response, password: str = Body(embed=True)):
        ip = request.client.host if request.client else ""
        if sessions.locked(ip):
            raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
        stored = cfg.secrets.get("DASHBOARD_PASSWORD_HASH")
        if not stored:
            raise HTTPException(409, "No password is set. Run `castellan set-password` on the host.")
        if not await asyncio.to_thread(check_password, password, stored):
            sessions.failed(ip)
            db.audit(f"web:{ip}", "login.failed")
            raise HTTPException(401, "Wrong password")
        response.set_cookie(COOKIE, sessions.create(ip), httponly=True, samesite="strict", max_age=int(cfg.get("dashboard.session_hours") * 3600),
                            secure=request.url.scheme == "https", path="/")
        db.audit(f"web:{ip}", "login")
        return {"ok": True}

    @api.post("/api/logout")
    async def logout(request: Request, response: Response):
        sessions.revoke(request.cookies.get(COOKIE, ""))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    # Overview
    def system_stats() -> dict:
        memory, disk = psutil.virtual_memory(), psutil.disk_usage(str(cfg.home))
        own = psutil.Process()
        return {"cpu": psutil.cpu_percent(), "cores": psutil.cpu_count(), "load": psutil.getloadavg()[0], "memory": memory.percent,
                "memory_used": memory.used, "memory_total": memory.total, "disk": disk.percent, "disk_used": disk.used, "disk_total": disk.total,
                "host_uptime": time.time() - psutil.boot_time(), "uptime": time.time() - app.started, "process_memory": own.memory_info().rss,
                "children": len(own.children(recursive=True))}

    async def provider_state(fresh: bool = False) -> list[dict]:
        return [{"name": n, "ok": h.ok, "detail": h.detail, "kind": h.kind, "reset_at": h.reset_at, "billing": app.providers[n].billing}
                for n, h in (await app.router.health_all(fresh)).items()]

    def usage() -> dict:
        rows = db.all("SELECT provider, billing, COUNT(*) runs, SUM(ok) ok, SUM(input_tokens) input_tokens, SUM(output_tokens) output_tokens, "
                      "SUM(cost_usd) cost_usd FROM routing_history WHERE created>? GROUP BY provider, billing", (time.time() - 30 * 86400,))
        metered = {}
        for name in ("openrouter", "anthropic"):
            if hasattr(app.providers.get(name), "spent"):
                metered[name] = {**app.providers[name].spent(), "daily_limit": cfg.get(f"{name}.daily_limit_usd"), "monthly_limit": cfg.get(f"{name}.monthly_limit_usd")}
        plans = [{"provider": n, "label": LABELS[n], **w} for n in ("claude", "chatgpt") if n in app.providers for w in app.providers[n].plan_usage()]
        return {"last_30_days": rows, "metered": metered, "plans": plans}

    @api.get("/api/overview")
    async def overview():
        counts = {r["state"]: r["n"] for r in db.all("SELECT state, COUNT(*) n FROM tasks WHERE kind<>'chat' AND parent_id IS NULL GROUP BY state")}
        activity = db.all("SELECT c.created, c.tool, c.agent, c.ok, c.duration_ms, c.task_id, substr(c.args,1,160) args, t.title FROM tool_calls c "
                          "LEFT JOIN tasks t ON t.id=c.task_id ORDER BY c.id DESC LIMIT 15")
        daily = db.all("SELECT date(finished,'unixepoch','localtime') day, SUM(state='completed') completed, SUM(state='failed') failed FROM tasks "
                       "WHERE kind<>'chat' AND parent_id IS NULL AND finished>? GROUP BY day", (time.time() - 15 * 86400,))
        return {"daily": daily, "version": __version__, "name": cfg.get("agent.name"), "model": cfg.get("routing.default"), "approvals": app.approvals.listing(), "problems": cfg.problems, "counts": counts,
                "active": db.all("SELECT id, title, state, role, model_used, kind, parent_id, depth, wait_reason, question, updated FROM tasks "
                                 "WHERE state NOT IN ('completed','failed','cancelled') ORDER BY created DESC LIMIT 30"),
                "activity": activity, "providers": await provider_state(), "system": system_stats(), "usage": usage(),
                "components": app.component_status(), "platforms": app.surfaces.status(),
                "heartbeat": app.heartbeat.last or db.setting("heartbeat.last")}

    @api.get("/api/system")
    async def system():
        return {**system_stats(), "components": app.component_status(), "providers": await provider_state(),
                "database_bytes": cfg.db_path.stat().st_size, "platforms": app.surfaces.status()}

    @api.get("/api/events")
    async def events(request: Request):
        async def stream():
            with app.bus.subscribe() as queue:
                yield ": connected\n\n"
                while not app.stopping and not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(queue.get(), 15)
                        yield f"data: {json.dumps(event, default=str)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    # Tasks
    @api.get("/api/tasks")
    async def tasks(state: str = "", kind: str = "", limit: int = 50, offset: int = 0):
        kinds = (kind,) if kind else ("task", "scheduled", "maintenance", "heartbeat")
        return orch.listing(tuple(s for s in state.split(",") if s), kinds, min(limit, 200), offset)

    @api.post("/api/tasks")
    async def create_task(body: dict = Body()):
        model = app.model_ref(str(body.get("model", "")))
        depends = [orch.own(OWNER, str(i))["id"] for i in body.get("depends_on", [])]
        project = app.projects.get(str(body["project"]))["id"] if body.get("project") else None
        return orch.submit(str(body.get("objective", "")), project_id=project, depends_on=depends, title=str(body.get("title", "")), role=str(body.get("role", "")), model="" if model == "auto" else model,
                           priority=min(max(int(body.get("priority", 5)), 2), 9))

    @api.get("/api/tasks/{ident}")
    async def task(ident: str):
        t = orch.get(ident)
        return {**t, "events": db.all("SELECT * FROM task_events WHERE root_id=? ORDER BY id DESC LIMIT 200", (t["root_id"],)),
                "tool_calls": db.all("SELECT * FROM tool_calls WHERE task_id=? ORDER BY id DESC LIMIT 200", (ident,)),
                "routing": db.all("SELECT * FROM routing_history WHERE task_id=? ORDER BY id DESC LIMIT 50", (ident,)),
                "children": db.all("SELECT id, title, role, state, model_used, result, error FROM tasks WHERE parent_id=? ORDER BY created", (ident,)),
                "artifacts": db.all("SELECT id, name, mime, created FROM artifacts WHERE task_id=? ORDER BY created", (t["root_id"],))}

    @api.post("/api/tasks/{ident}/{action}")
    async def control(ident: str, action: str, body: dict = Body(default={})):
        if action == "answer":
            return orch.answer(ident, str(body.get("answer", "")), "dashboard")
        if action == "prioritize":
            return orch.prioritize(ident, min(max(int(body["priority"]), 2), 9), "dashboard")
        if action not in ("cancel", "pause", "resume"):
            raise HTTPException(404, "unknown action")
        return getattr(orch, action)(ident, "dashboard")

    # Agents
    @api.get("/api/agents")
    async def agents():
        running = db.all("SELECT id, root_id, parent_id, title, role, state, model_used, depth, started, kind FROM tasks "
                         "WHERE state IN ('planning','running','delegated') ORDER BY root_id, depth, created")
        for row in running:
            row["last_action"] = db.one("SELECT tool, substr(args,1,160) args, created FROM tool_calls WHERE task_id=? ORDER BY id DESC LIMIT 1", (row["id"],))
        roles = [{"name": n, "file": f"agents/{n}.yaml", "custom": cfg.read(f"agents/{n}.yaml") != cfg.default_text(f"agents/{n}.yaml"), **a} for n, a in cfg.agents.items()]
        recent = db.all("SELECT id, title, role, state, model_used, active_s, created FROM tasks WHERE kind='subagent' ORDER BY created DESC LIMIT 25")
        return {"running": running, "roles": roles, "recent": recent, "limits": cfg.get("limits"), "slots_used": orch.slots.used,
                "groups": sorted({t.group for t in app.registry.tools.values()} | {"skill"})}

    # Models and routing
    @api.get("/api/models")
    async def models():
        return {"models": [m.public() for m in await app.router.models()], "providers": await provider_state(), "model": cfg.get("routing.default"), "source": cfg.source("routing.default"),
                "overrides": app.overrides.listing(), "api_billing": app.providers["anthropic"].authorization() if "anthropic" in app.providers else None,
                "policies": cfg.get("routing.policies"), "categories": CATEGORIES, "usage": usage(),
                "history": db.all("SELECT * FROM routing_history ORDER BY id DESC LIMIT 60")}

    @api.post("/api/models/select")
    async def select(ref: str = Body(embed=True)):
        return {"model": app.set_model(ref, "dashboard")}

    @api.post("/api/providers/anthropic/{action}")
    async def api_billing(action: str):
        """Enabling only asks: the owner confirms it in a second step, where the terms and limits are shown."""
        if action == "enable":
            return app.request_api_billing(OWNER, "dashboard")
        if action == "disable":
            return {"message": app.disable_api_billing(OWNER, "dashboard")}
        raise HTTPException(404, "unknown action")

    # Signing in to a plan. The answers hold a one-time address or code, never a credential.
    @api.post("/api/signin/{name}")
    async def signin(name: str):
        return await app.signin.start(name, OWNER, "dashboard")

    @api.post("/api/signin/{name}/code")
    async def signin_code(name: str, code: str = Body(embed=True)):
        return {"message": await app.signin.submit(name, code, OWNER)}

    @api.delete("/api/signin/{name}")
    async def signin_cancel(name: str):
        await app.signin.cancel(name)
        return {"ok": True}

    @api.post("/api/providers/refresh")
    async def refresh():
        return await provider_state(True)

    # Memory
    @api.get("/api/memories")
    async def memories(q: str = "", kind: str = "", status: str = "active", semantic: bool = False, limit: int = 50, offset: int = 0):
        if semantic and q:
            found = await app.memory.search(q, min(limit, 100), [kind] if kind else None, touch=False, scopes=app.access.memory_scopes(OWNER))
            return {"items": found, "total": len(found)}
        items, total = app.memory.listing(q, kind, status, min(limit, 200), offset, scopes=app.access.memory_scopes(OWNER))
        return {"items": items, "total": total}

    @api.post("/api/memories")
    async def add_memory(body: dict = Body()):
        return await app.memory.add(str(body.get("content", "")), str(body.get("kind", "fact")), float(body.get("importance", 0.6)), str(body.get("tags", "")),
                                    trust="owner", source_type="dashboard")

    @api.patch("/api/memories/{ident}")
    async def edit_memory(ident: int, body: dict = Body()):
        if not await app.memory.edit(ident, **{k: body.get(k) for k in ("content", "kind", "importance", "tags", "trust", "status")}):
            raise HTTPException(404, "no such memory")
        return {"ok": True}

    @api.delete("/api/memories/{ident}")
    async def delete_memory(ident: int):
        if not app.memory.delete(ident):
            raise HTTPException(404, "no such memory")
        db.audit("dashboard", "memory.delete", str(ident))
        return {"ok": True}

    @api.get("/api/memories/export")
    async def export_memories():
        return Response(app.memory.export(), media_type="application/json", headers={"Content-Disposition": "attachment; filename=memories.json"})

    @api.post("/api/memories/consolidate")
    async def consolidate():
        return await app.memory.consolidate()

    # Skills
    @api.get("/api/skills")
    async def skills():
        return app.skills.listing()

    @api.get("/api/skills/{name}")
    async def skill(name: str):
        folder = app.skills.folder(name)
        app.skills.get(name)
        files = {str(p.relative_to(folder)): p.read_text(errors="replace")[:50_000] for p in sorted(folder.rglob("*")) if p.is_file()}
        return {"files": files}

    @api.post("/api/skills/install")
    async def install_skill(source: str = Body(embed=True)):
        db.audit("dashboard", "skill.install", source)
        return await app.skills.install(source.strip())

    @api.post("/api/skills/{name}/{action}")
    async def skill_action(name: str, action: str, body: dict = Body(default={})):
        db.audit("dashboard", f"skill.{action}", name)
        if action in ("enable", "disable"):
            app.skills.set_enabled(name, action == "enable")
            return {"ok": True}
        if action == "update":
            return await app.skills.update(name)
        if action == "rollback":
            return await app.skills.rollback(name, int(body["version"]))
        raise HTTPException(404, "unknown action")

    @api.delete("/api/skills/{name}")
    async def remove_skill(name: str):
        app.skills.remove(name)
        db.audit("dashboard", "skill.remove", name)
        return {"ok": True}

    @api.get("/api/mcp")
    async def mcp_servers():
        return {"servers": app.mcp_client.listing(), "agents_without": agents_without_group(cfg) if cfg.get("mcp.servers") else []}

    # Other servers
    @api.get("/api/servers")
    async def servers():
        return {"servers": await app.servers.listing(), "agents": [name for name, a in cfg.agents.items() if "host" in a["tools"]]}

    @api.put("/api/servers/{name}")
    async def save_server(name: str, values: dict = Body(), create: bool = Body(default=False)):
        if "host_key" in values:
            raise ValueError("the identity is confirmed on its own")
        if create and name in app.servers.all():
            raise ValueError(f"there is a server {name} already")
        app.configure(app.servers.changed(name, values), "dashboard")
        return {"ok": True}

    @api.post("/api/servers/{name}/{action}")
    async def server_action(name: str, action: str, body: dict = Body(default={})):
        if action == "scan":
            return await app.servers.scan(name)
        if action == "test":
            return await app.servers.test(name)
        app.servers.get(name)
        if action == "trust":
            app.configure(app.servers.changed(name, {"host_key": str(body.get("host_key", ""))}), "dashboard")
        elif action == "key":
            await app.servers.store_key(name, str(body.get("text", "")))
        elif action == "new-key":
            app.servers.forget_key(name)
        else:
            raise ValueError(f"unknown action {action}")
        db.audit("dashboard", f"server.{action}", name)
        return {"ok": True}

    @api.delete("/api/servers/{name}")
    async def remove_server(name: str):
        app.configure(app.servers.changed(name, None), "dashboard")
        app.servers.forget_key(name)
        db.audit("dashboard", "server.remove", name)
        return {"ok": True}

    # Schedule
    @api.get("/api/jobs")
    async def jobs():
        return app.scheduler.listing()

    @api.post("/api/jobs")
    async def create_job(body: dict = Body()):
        fields = {k: body[k] for k in ("name", "kind", "spec", "action", "payload", "condition", "notify", "timezone", "role", "model") if body.get(k)}
        for key in ("kind", "spec", "action", "payload"):
            if key not in fields:
                raise ValueError(f"{key} is required")
        return app.scheduler.create(fields.pop("name", ""), actor="dashboard", **fields)

    @api.post("/api/jobs/{ident}/{action}")
    async def job_action(ident: str, action: str):
        if action == "run":
            app.scheduler.run_now(app.scheduler.get(ident))
        elif action in ("enable", "disable"):
            app.scheduler.set_enabled(ident, action == "enable")
        else:
            raise HTTPException(404, "unknown action")
        return app.scheduler.get(ident)

    @api.delete("/api/jobs/{ident}")
    async def delete_job(ident: str):
        app.scheduler.delete(ident, "dashboard")
        return {"ok": True}

    @api.post("/api/heartbeat")
    async def heartbeat():
        return await app.heartbeat.beat(force_wake=True)

    @api.get("/api/heartbeat/file")
    async def heartbeat_file():
        return {"text": cfg.read("tasks/standing-instructions.md")}

    @api.put("/api/heartbeat/file")
    async def save_heartbeat(text: str = Body(embed=True)):
        app._reloaded(cfg.save("tasks/standing-instructions.md", text, "dashboard"), "dashboard")
        return {"ok": True}

    # Browser
    @api.get("/api/browser")
    async def browser():
        ok, detail = app.browser.available()
        return {"available": ok, "detail": detail, "sessions": await app.browser.status(), "activity": app.browser.activity[::-1]}

    @api.get("/api/browser/{name}/screenshot")
    async def browser_shot(name: str):
        return {"image": await app.browser.screenshot(name)}

    # Logs
    @api.get("/api/logs")
    async def logs(kind: str = "agent", q: str = "", limit: int = 200):
        limit = min(limit, 1000)
        if kind == "audit":
            return db.all("SELECT * FROM audit WHERE action LIKE ? OR detail LIKE ? OR actor LIKE ? ORDER BY id DESC LIMIT ?", (*[f"%{q}%"] * 3, limit))
        if kind == "tools":
            return db.all("SELECT * FROM tool_calls WHERE tool LIKE ? OR args LIKE ? ORDER BY id DESC LIMIT ?", (*[f"%{q}%"] * 2, limit))
        if kind == "providers":
            return db.all("SELECT * FROM routing_history WHERE model LIKE ? OR reason LIKE ? OR error LIKE ? ORDER BY id DESC LIMIT ?", (*[f"%{q}%"] * 3, limit))
        rows = await asyncio.to_thread(read_logs, cfg.dir("logs") / "castellan.jsonl", 5000)
        if kind == "errors":
            rows = [r for r in rows if r.get("level") in ("warning", "error", "critical")]
        if q:
            rows = [r for r in rows if q.lower() in json.dumps(r).lower()]
        return rows[-limit:][::-1]

    # Settings
    @api.get("/api/settings")
    async def settings():
        return {"secrets": {k: bool(cfg.secrets.get(k)) for k in cfg.secrets.names()}, "settings": exact(cfg.describe()),
                "folders": {"config": str(cfg.config_dir), "data": str(cfg.home), "logs": str(cfg.log_dir)}, "self_update": app.selfdev.status()}

    @api.patch("/api/settings")
    async def change_settings(changes: dict[str, Any] = Body()):
        app.configure(changes, "dashboard")
        return {"ok": True}

    # Configuration files
    def file_info(name: str) -> dict:
        path = cfg.path(name)
        return {"name": name, "modified": path.stat().st_mtime if path.exists() else None, "customized": cfg.read(name) != cfg.default_text(name),
                "bundled": bool(cfg.default_text(name)), "problems": [p["message"] for p in cfg.problems if p["file"] == name]}

    @api.get("/api/config")
    async def config():
        return {"files": [file_info(n) for n in cfg.file_names()], "problems": cfg.problems, "folder": str(cfg.config_dir), "loaded": cfg.loaded_at}

    @api.get("/api/config/file")
    async def config_file(name: str):
        return {**file_info(name), "text": cfg.read(name), "default": cfg.default_text(name), "versions": cfg.versions(name)}

    @api.get("/api/config/version")
    async def config_version(name: str, id: str):
        cfg.path(name)
        return {"text": cfg.version_text(name, id)}

    @api.post("/api/config/check")
    async def config_check(name: str = Body(), text: str = Body()):
        return {"problems": cfg.check(name, text)}

    @api.put("/api/config/file")
    async def config_save(name: str = Body(), text: str = Body(), modified: float | None = Body(default=None)):
        current = file_info(name)["modified"]
        if modified and current and abs(current - modified) > 0.001:
            raise HTTPException(409, "This file changed since you opened it. Reload it to see the new version.")
        changed = cfg.save(name, text, "dashboard")
        app._reloaded(changed, "dashboard")
        return {"changed": changed, **file_info(name)}

    @api.post("/api/config/restore")
    async def config_restore(name: str = Body(), id: str = Body(default="")):
        """Without an id, return to the bundled default."""
        text = cfg.version_text(name, id) if id else cfg.default_text(name)
        if not text:
            raise ValueError("this file has no bundled default")
        changed = cfg.save(name, text, "dashboard")
        app._reloaded(changed, "dashboard")
        return {"changed": changed}

    @api.delete("/api/config/agents/{name}")
    async def config_delete_agent(name: str):
        cfg.delete_agent(name, "dashboard")
        db.audit("dashboard", "config.change", f"deleted agents/{name}.yaml")
        return {"ok": True}

    @api.post("/api/config/reload")
    async def config_reload():
        return {"changed": app.reload("dashboard")}

    @api.get("/api/config/export")
    async def config_export():
        path = await asyncio.to_thread(backup.export_config, cfg)
        return FileResponse(path, filename=path.name)

    @api.post("/api/config/import")
    async def config_import(file: UploadFile):
        data = await file.read(5_000_001)
        if len(data) > 5_000_000:
            raise HTTPException(413, "configuration archives are limited to 5 MB")
        path = cfg.dir("run") / "import.tar.gz"
        path.write_bytes(data)
        try:
            changed = backup.import_config(cfg, path, "dashboard")
        except (OSError, EOFError, tarfile.TarError) as exc:
            raise ValueError(f"not a readable archive: {exc}") from exc
        finally:
            path.unlink(missing_ok=True)
        app._reloaded(changed, "dashboard")
        return {"changed": changed}

    # Queue and approvals
    @api.get("/api/queue")
    async def queue():
        return orch.queue()

    @api.get("/api/approvals")
    async def approvals(state: str = "pending"):
        return app.approvals.listing(state)

    @api.post("/api/approvals/{ident}/{answer}")
    async def decide(ident: str, answer: str):
        if answer not in ("approve", "decline"):
            raise HTTPException(404, "unknown action")
        return {"message": await app.approvals.decide(ident, answer == "approve", OWNER, "dashboard")}

    # Conversations and projects
    @api.get("/api/conversations")
    async def conversations(q: str = "", status: str = ""):
        return await app.conversations.search(OWNER, q, 20) if q.strip() else app.conversations.listing(OWNER, status, 100)

    @api.get("/api/conversations/{ident}")
    async def conversation(ident: str):
        conv = app.conversations.allowed(OWNER, ident)
        return {**conv, "record": app.conversations.render(conv), "url": app.surfaces.link(conv),
                "messages": db.all("SELECT id, role, content, author, author_name, created, model, task_id FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 100", (ident,))[::-1]}

    @api.get("/api/conversations/{ident}/export")
    async def export_conversation(ident: str, format: str = "md"):
        if format not in ("md", "json"):
            raise ValueError("format must be md or json")
        text = app.conversations.export(app.conversations.allowed(OWNER, ident), format)
        return Response(text, media_type="text/markdown" if format == "md" else "application/json", headers={"Content-Disposition": f"attachment; filename={ident}.{format}"})

    @api.post("/api/conversations/{ident}/{action}")
    async def conversation_action(ident: str, action: str):
        conv = app.conversations.allowed(OWNER, ident)
        if action == "summarize":
            await app.conversations.summarize(conv)
        elif action == "archive":
            return {"message": await workspace.archive_conversation(app, ident, "dashboard")}
        elif action == "reopen":
            app.conversations.set_status(conv, "active", "dashboard")
        else:
            raise HTTPException(404, "unknown action")
        return {"message": "Done"}

    @api.get("/api/projects")
    async def projects():
        return app.projects.listing(OWNER)

    @api.post("/api/projects")
    async def create_project(name: str = Body(), purpose: str = Body(default=""), shared: bool = Body(default=False)):
        return app.projects.create(name, OWNER, purpose, shared)

    @api.get("/api/projects/{ident}")
    async def project(ident: str):
        found = app.projects.get(ident)
        return {**found, "record": app.projects.render(found)}

    @api.get("/api/projects/{ident}/export")
    async def export_project(ident: str, format: str = "md"):
        if format not in ("md", "json"):
            raise ValueError("format must be md or json")
        found = app.projects.get(ident)
        return Response(app.projects.export(found, format), media_type="text/markdown" if format == "md" else "application/json",
                        headers={"Content-Disposition": f"attachment; filename={found['slug']}.{format}"})

    @api.post("/api/projects/{ident}/{action}")
    async def project_action(ident: str, action: str):
        found = app.projects.get(ident)
        if action == "summarize":
            await app.projects.summarize(found)
        elif action == "archive":
            return {"message": await workspace.archive_project(app, found["id"], "dashboard")}
        elif action in ("share", "unshare", "reopen"):
            app.projects.update(found, OWNER, **({"status": "active"} if action == "reopen" else {"visibility": "shared" if action == "share" else "private"}))
        else:
            raise HTTPException(404, "unknown action")
        return {"message": "Done"}

    @api.put("/api/secrets/{name}")
    async def set_secret(name: str, request: Request, response: Response, value: str = Body(embed=True)):
        if name == "DASHBOARD_PASSWORD":
            cfg.secrets.set("DASHBOARD_PASSWORD_HASH", await asyncio.to_thread(hash_password, value))
            sessions.revoke_all()
            response.set_cookie(COOKIE, sessions.create(request.client.host if request.client else ""), httponly=True, samesite="strict",
                                secure=request.url.scheme == "https", path="/")
        elif name in ("DISCORD_TOKEN", "TELEGRAM_TOKEN", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY") or SECRET_NAME.fullmatch(name):
            log.register_secrets([value.strip()])
            cfg.secrets.set(name, value.strip())
            app.secrets_changed()
        else:
            raise HTTPException(404, "unknown secret")
        db.audit("dashboard", "secret.set", name)
        return {"ok": True}

    @api.post("/api/restart")
    async def restart():
        db.audit("dashboard", "restart")
        asyncio.get_running_loop().call_later(0.5, lambda: app.request_stop(restart=True))
        return {"ok": True}

    @api.post("/api/self-update/{action}")
    async def self_update(action: str):
        if action == "apply":
            message = await app.selfdev.apply("dashboard")
        elif action == "rollback":
            message = await app.selfdev.rollback("dashboard")
        elif action == "reject":
            db.set_setting("self_update.proposal", None)
            return {"message": "Proposal discarded."}
        else:
            raise HTTPException(404, "unknown action")
        asyncio.get_running_loop().call_later(0.5, lambda: app.request_stop(restart=True))
        return {"message": message}

    # Backups
    @api.get("/api/backups")
    async def backups():
        return [{"name": p.name, "size": p.stat().st_size, "created": p.stat().st_mtime} for p in sorted(cfg.dir("backups").glob("*.tar.gz"), reverse=True)]

    @api.post("/api/backups")
    async def make_backup():
        path = await asyncio.to_thread(backup.create, cfg)
        db.audit("dashboard", "backup.create", path.name)
        return {"name": path.name}

    @api.get("/api/backups/{name}")
    async def get_backup(name: str):
        path = (cfg.dir("backups") / name).resolve()
        if path.parent != cfg.dir("backups").resolve() or not path.is_file():
            raise HTTPException(404, "no such backup")
        return FileResponse(path, filename=path.name)

    # Chat
    @api.get("/api/chat")
    async def chat_history():
        conv = app.conversation("dashboard", "owner", "Dashboard")
        rows = db.all("SELECT * FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 100", (conv["id"],))[::-1]
        for row in rows:
            row["attachments"] = json.loads(row["attachments"])
            ended = row["role"] == "user" and row["task_id"] and db.one("SELECT state, error FROM tasks WHERE id=? AND kind='chat'", (row["task_id"],))
            row["problem"] = {"failed": f"Not answered: {ended['error']}", "cancelled": "Stopped"}.get(ended["state"], "") if ended else ""
        busy = db.one("SELECT id FROM tasks WHERE conversation_id=? AND kind='chat' AND state NOT IN ('completed','failed','cancelled') ORDER BY created LIMIT 1", (conv["id"],))
        return {"conversation_id": conv["id"], "messages": rows, "busy": busy["id"] if busy else None}

    @api.post("/api/chat")
    async def chat(body: dict = Body()):
        rows = [db.one("SELECT id, name, path, mime FROM artifacts WHERE id=?", (str(i),)) for i in body.get("attachments", [])]
        task = app.receive(app.conversation("dashboard", "owner", "Dashboard"), str(body.get("text", "")), [r for r in rows if r])
        return {"task_id": task["id"]}

    @api.delete("/api/chat")
    async def clear_chat():
        app.reset_conversation(app.conversation("dashboard", "owner", "Dashboard"))
        return {"ok": True}

    @api.post("/api/uploads")
    async def upload(file: UploadFile):
        data = await file.read(50_000_001)
        if len(data) > 50_000_000:
            raise HTTPException(413, "files are limited to 50 MB")
        return app.store_upload(file.filename or "file", data, file.content_type)

    @api.get("/api/artifacts/{ident}")
    async def artifact(ident: str):
        row = db.one("SELECT * FROM artifacts WHERE id=?", (ident,))
        if not row or not Path(row["path"]).is_file():
            raise HTTPException(404, "no such file")
        inline = row["mime"] in ("image/png", "image/jpeg", "image/gif", "image/webp")
        return FileResponse(row["path"], media_type=row["mime"] if inline else "application/octet-stream", filename=row["name"],
                            content_disposition_type="inline" if inline else "attachment")

    # Frontend
    @api.get("/{path:path}")
    async def frontend(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "not found")
        file = (STATIC / path).resolve()
        if path and file.is_relative_to(STATIC.resolve()) and file.is_file():
            return FileResponse(file, headers={"Cache-Control": "public, max-age=31536000, immutable"} if path.startswith("assets/") else None)
        if (STATIC / "index.html").exists():
            return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
        return Response("The dashboard is not built. Run: cd dashboard && npm ci && npm run build", 503)

    return api


async def serve(app) -> None:
    host, port = container.dashboard_address(app.cfg)
    server = uvicorn.Server(uvicorn.Config(create_api(app), host=host, port=port, log_config=None, access_log=False, lifespan="off",
                                           timeout_graceful_shutdown=3))
    server.capture_signals = contextlib.nullcontext  # the application owns signal handling
    log.event(logger, "dashboard listening", url=f"http://{host}:{port}")
    try:
        await server.serve()
    except SystemExit:  # uvicorn exits like this when the port is taken
        raise RuntimeError(f"the dashboard could not listen on {host}:{port}") from None

import asyncio
import json

import httpx
import pytest

from castellan.providers.anthropic_api import AnthropicApiProvider
from castellan.providers.base import ProviderError
from castellan.web.api import create_api
from castellan.web.auth import hash_password
from tests.conftest import wait_state

H = {"X-Castellan": "1"}


@pytest.fixture
async def web(make_app):
    app = await make_app(lambda req: "pong")
    app.cfg.secrets.set("DASHBOARD_PASSWORD_HASH", hash_password("correct horse"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_api(app)), base_url="http://localhost:8787", headers=H) as client:
        client.app = app
        yield client


@pytest.fixture
async def owner(web):
    assert (await web.post("/api/login", json={"password": "correct horse"})).status_code == 200
    return web


async def test_everything_needs_a_session(web):
    paths = {r.path for r in web._transport.app.routes if getattr(r, "path", "").startswith("/api/")} - {"/api/login", "/api/session"}
    assert len(paths) > 25
    for path in paths:
        assert (await web.get(path.replace("{ident}", "1").replace("{name}", "x").replace("{action}", "run"))).status_code == 401, path


async def test_login_lockout_logout(web):
    good = {"password": "correct horse"}
    r = await web.post("/api/login", json=good)
    assert "HttpOnly" in r.headers["set-cookie"] and "samesite=strict" in r.headers["set-cookie"].lower()
    assert (await web.get("/api/overview")).status_code == 200
    await web.post("/api/logout")
    assert (await web.get("/api/overview")).status_code == 401
    for _ in range(5):
        assert (await web.post("/api/login", json={"password": "nope"})).status_code == 401
    assert (await web.post("/api/login", json=good)).status_code == 429


async def test_cross_site_and_rebinding_are_refused(owner):
    r = await owner.post("/api/restart", headers={"X-Castellan": ""})
    assert r.status_code == 403
    assert (await owner.get("/api/session", headers={"Host": "evil.example"})).status_code == 421
    assert (await owner.get("/api/session", headers={"Host": "192.168.1.5:8787"})).status_code == 200


async def test_reads(owner):
    for path in ("overview", "system", "tasks", "agents", "models", "memories", "skills", "jobs", "heartbeat/file", "browser", "settings", "backups", "chat",
                 "config", "queue", "approvals", "conversations", "projects", "logs", "logs?kind=errors", "logs?kind=tools", "logs?kind=audit", "logs?kind=providers", "skills/docker-admin", "memories/export"):
        r = await owner.get(f"/api/{path}")
        assert r.status_code == 200, (path, r.text)
    assert "scrypt" not in (await owner.get("/api/settings")).text


async def test_tasks_and_chat(owner):
    task = (await owner.post("/api/tasks", json={"objective": "Do it"})).json()
    await wait_state(owner.app, task["id"], "completed")
    detail = (await owner.get(f"/api/tasks/{task['id']}")).json()
    assert detail["result"] == "pong" and detail["routing"][0]["reason"]
    assert (await owner.post(f"/api/tasks/{task['id']}/pause")).status_code == 400
    up = (await owner.post("/api/uploads", files={"file": ("x.html", b"<script>", "text/html")})).json()
    sent = (await owner.post("/api/chat", json={"text": "hello", "attachments": [up["id"]]})).json()
    await wait_state(owner.app, sent["task_id"], "completed")
    assert [m["content"] for m in (await owner.get("/api/chat")).json()["messages"]] == ["hello", "pong"]
    file = await owner.get(f"/api/artifacts/{up['id']}")
    assert file.headers["content-disposition"].startswith("attachment") and "html" not in file.headers["content-type"]


async def test_settings_and_secrets(owner):
    assert (await owner.patch("/api/settings", json={"limits.max_turns": 12})).json() == {"ok": True} and owner.app.cfg.get("limits.max_turns") == 12
    for bad in ({"limits.nope": 1}, {"limits.max_turns": "many"}, {"limits": {"max_turns": "x"}}, {"dashboard.port": True}):
        assert (await owner.patch("/api/settings", json=bad)).status_code == 400
    assert (await owner.put("/api/secrets/OPENROUTER_API_KEY", json={"value": "sk-or-secretvalue123"})).status_code == 200
    everything = (await owner.get("/api/settings")).text + json.dumps(owner.app.db.all("SELECT * FROM settings") + owner.app.db.all("SELECT * FROM audit"))
    assert "secretvalue123" not in everything
    assert (owner.app.cfg.home / "secrets/castellan.env").stat().st_mode & 0o077 == 0
    assert (await owner.put("/api/secrets/NOPE", json={"value": "x"})).status_code == 404


async def test_files_outside_the_dashboard_are_not_served(owner):
    assert "root:" not in (await owner.get("/..%2f..%2f..%2f..%2f..%2fetc/passwd")).text
    assert (await owner.get("/api/backups/..%2f.env")).status_code == 404


async def test_memory_jobs_roles(owner):
    made = (await owner.post("/api/memories", json={"content": "Prefers tea", "kind": "preference"})).json()
    assert (await owner.patch(f"/api/memories/{made['id']}", json={"content": "Prefers coffee"})).status_code == 200
    assert (await owner.get("/api/memories?q=coffee")).json()["total"] == 1
    assert (await owner.delete(f"/api/memories/{made['id']}")).status_code == 200
    job = (await owner.post("/api/jobs", json={"kind": "interval", "spec": "1h", "action": "shell", "payload": "true"})).json()
    assert (await owner.post(f"/api/jobs/{job['id']}/disable")).json()["enabled"] == 0
    assert (await owner.post("/api/jobs", json={"kind": "cron", "spec": "bad", "action": "shell", "payload": "x"})).status_code == 400


async def test_config_editor(owner):
    everything = (await owner.get("/api/config")).json()
    assert {"agent/personality.md", "agents/researcher.yaml", "discord/discord.yaml"} <= {f["name"] for f in everything["files"]}
    name = "agents/scribe.yaml"
    text = "description: Writes reports\ninstructions: Write clearly.\ntools: [memory]\n"
    bad = await owner.put("/api/config/file", json={"name": name, "text": text + "tools: [nope]\n"})
    assert bad.status_code == 400 and bad.json()["problems"]
    assert (await owner.post("/api/config/check", json={"name": name, "text": text})).json()["problems"] == []
    assert (await owner.put("/api/config/file", json={"name": name, "text": text})).status_code == 200
    assert "scribe" in {r["name"] for r in (await owner.get("/api/agents")).json()["roles"]}
    file = (await owner.get(f"/api/config/file?name={name}")).json()
    stale = await owner.put("/api/config/file", json={"name": name, "text": text, "modified": file["modified"] - 5})
    assert stale.status_code == 409
    await owner.put("/api/config/file", json={"name": name, "text": text.replace("clearly", "briefly"), "modified": file["modified"]})
    older = (await owner.get(f"/api/config/file?name={name}")).json()["versions"][-1]
    assert "clearly" in (await owner.get("/api/config/version", params={"name": name, "id": older["id"]})).json()["text"]
    assert (await owner.post("/api/config/restore", json={"name": name, "id": older["id"]})).status_code == 200
    assert owner.app.cfg.agents["scribe"]["instructions"] == "Write clearly."
    archive = (await owner.get("/api/config/export")).content
    assert (await owner.delete("/api/config/agents/scribe")).status_code == 200 and "scribe" not in owner.app.cfg.agents
    assert (await owner.post("/api/config/import", files={"file": ("c.tar.gz", archive)})).status_code == 200 and "scribe" in owner.app.cfg.agents
    assert (await owner.post("/api/config/import", files={"file": ("c.tar.gz", b"junk")})).status_code == 400
    for path in ("../../etc/passwd", "agents/../../x.yaml", "secrets/castellan.env"):
        assert (await owner.get("/api/config/file", params={"name": path})).status_code == 400


async def test_projects_conversations_and_approvals(owner):
    sent = (await owner.post("/api/chat", json={"text": "about lighthouses"})).json()
    await wait_state(owner.app, sent["task_id"], "completed")
    conv = (await owner.get("/api/conversations")).json()[0]
    assert "lighthouses" in str((await owner.get(f"/api/conversations/{conv['id']}")).json()["messages"])
    assert (await owner.get("/api/conversations?q=lighthouses")).json()[0]["id"] == conv["id"]
    assert "lighthouses" in (await owner.get(f"/api/conversations/{conv['id']}/export")).text
    made = (await owner.post("/api/projects", json={"name": "Harbor", "purpose": "Map it"})).json()
    assert "Map it" in (await owner.get(f"/api/projects/{made['id']}")).json()["record"]
    assert (await owner.post(f"/api/projects/{made['id']}/share")).status_code == 200
    owner.app.providers["anthropic"] = AnthropicApiProvider(owner.app.cfg, owner.app.db)
    assert (await owner.post("/api/providers/anthropic/enable")).status_code == 400  # no key stored
    await owner.put("/api/secrets/ANTHROPIC_API_KEY", json={"value": "sk-ant-test-0000000000"})
    ask = (await owner.post("/api/providers/anthropic/enable")).json()
    assert ask["state"] == "pending" and (await owner.get("/api/models")).json()["api_billing"] is None
    assert (await owner.post(f"/api/approvals/{ask['id']}/approve")).status_code == 200
    assert (await owner.get("/api/models")).json()["api_billing"]["by"] == "dashboard"
    await owner.post("/api/providers/anthropic/disable")
    assert (await owner.get("/api/models")).json()["api_billing"] is None


async def test_long_discord_ids_survive_the_dashboard(owner):
    http = owner
    ident = "123456789012345678"
    assert (await http.patch("/api/settings", json={"access.owner_id": ident})).status_code == 200
    rows = (await http.get("/api/settings")).json()["settings"]
    assert next(r["value"] for r in rows if r["path"] == "access.owner_id") == ident
    assert str(owner.app.cfg.get("access.owner_id")) == ident


async def test_a_failed_answer_is_shown_with_its_reason(owner):
    def broken(req):
        raise ProviderError("failed", "the model is on fire")
    owner.app.providers["claude"].handler = broken
    task = (await owner.post("/api/chat", json={"text": "hi"})).json()["task_id"]
    await wait_state(owner.app, task, "failed")
    history = (await owner.get("/api/chat")).json()
    assert history["busy"] is None and "on fire" in history["messages"][-1]["problem"]


async def test_live_updates_end_when_the_agent_stops(owner):
    owner.app.stopping = True
    assert (await asyncio.wait_for(owner.get("/api/events"), 5)).text == ": connected\n\n"

import json

import httpx
import pytest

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
                 "logs", "logs?kind=errors", "logs?kind=tools", "logs?kind=audit", "logs?kind=providers", "skills/docker-admin", "memories/export"):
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
    assert (await owner.patch("/api/settings", json={"limits.max_turns": 12})).json()["limits"]["max_turns"] == 12
    for bad in ({"limits.nope": 1}, {"limits.max_turns": "many"}, {"limits": {"max_turns": "x"}}, {"dashboard.port": True}):
        assert (await owner.patch("/api/settings", json=bad)).status_code == 400
    assert (await owner.put("/api/secrets/OPENROUTER_API_KEY", json={"value": "sk-or-secretvalue123"})).status_code == 200
    everything = (await owner.get("/api/settings")).text + json.dumps(owner.app.db.all("SELECT * FROM settings") + owner.app.db.all("SELECT * FROM audit"))
    assert "secretvalue123" not in everything
    assert (owner.app.cfg.home / ".env").stat().st_mode & 0o077 == 0
    assert (await owner.put("/api/secrets/ANTHROPIC_API_KEY", json={"value": "x"})).status_code == 404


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
    assert (await owner.put("/api/roles/coding", json={"model": "claude/haiku"})).json()["model"] == "claude/haiku"
    assert (await owner.put("/api/roles/coding", json={})).json().get("model", "") == ""

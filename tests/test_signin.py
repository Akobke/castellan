"""Signing in to Claude and ChatGPT from Discord and the dashboard, with stand-ins for both programs."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from castellan.access import OWNER as BOSS, Denied, Principal
from castellan.discord_bot import CodeForm, SignInButton, buttons_view
from castellan.signin import SignIn
from tests.conftest import wait_state
from tests.test_discord import ANN, GUILD, OWNER, message, world  # noqa: F401

RIGHT, WRONG = "right-code-right-code#state-state-state-1", "wrong-code-wrong-code#state-state-state-1"
OUT = {"loggedIn": False, "authMethod": "none"}


def click(user, guild=None):
    shown = []

    async def say(text="", **kw):
        shown.append((text, kw))

    async def modal(form):
        shown.append((form, {}))

    async def defer(**kw):
        pass
    return NS(user=NS(id=user, display_name="x"), guild_id=guild, guild=guild, response=NS(send_message=say, send_modal=modal, defer=defer), followup=NS(send=say), shown=shown)


def everything_stored(app):
    rows = [app.db.all(f"SELECT * FROM {t}") for t in ("messages", "audit", "task_events", "tasks", "outbox", "settings", "tool_calls")]
    logs = "".join(p.read_text() for p in app.cfg.log_dir.rglob("*") if p.is_file())
    files = "".join(p.read_text(errors="replace") for p in app.cfg.dir("conversations").rglob("*") if p.is_file())
    return json.dumps(rows, default=str) + logs + files


@pytest.fixture
async def w(world, fake_cli):  # noqa: F811
    fake_cli.scenario(auth=OUT)
    w = await world(claude=fake_cli.provider)
    w.cli = fake_cli
    return w


async def test_the_whole_way_in_discord(w):
    task = w.app.orchestrator.submit("Check the backups")
    await wait_state(w.app, task["id"], "waiting")
    await w.bot.flush()
    asked = [m for m in w.dm.sent if m.embed and "Sign in to Claude" in (m.embed.title or "")]
    assert len(asked) == 1 and asked[0].view.children[0].item.label == "Sign in"

    i = click(OWNER)
    await w.bot.signin_button(i, "claude", "start")
    text, options = i.shown[0]
    assert options["ephemeral"] and options["view"].children[0].url.startswith("https://claude.com/cai/oauth/authorize") and "Enter code" in text
    env = json.loads(w.cli.pid.with_name("login_env.json").read_text())
    assert env["BROWSER"] == "/usr/bin/true" and not [k for k in env if "API_KEY" in k or "OAUTH" in k]
    i = click(OWNER)
    await w.bot.signin_button(i, "claude", "code")
    assert isinstance(i.shown[0][0], CodeForm)
    i = click(OWNER)
    await w.bot.signin_code(i, "claude", f" {RIGHT} ")
    assert "signed in to Claude again" in i.shown[0][0] and "1 waiting task will continue" in i.shown[0][0]
    await wait_state(w.app, task["id"], "completed", timeout=20)
    assert "right-code" not in everything_stored(w.app)


async def test_only_the_owner_can_start_or_finish(w):
    for step in ("start", "code"):
        i = click(ANN, GUILD)
        await w.bot.signin_button(i, "claude", step)
        assert "Only the owner" in i.shown[0][0]
    i = click(ANN, GUILD)
    await w.bot.signin_code(i, "claude", RIGHT)
    assert "Only the owner" in i.shown[0][0] and not w.app.signin.attempts
    for call in (w.app.signin.start("claude", Principal("member", str(ANN)), "x"), w.app.signin.submit("claude", RIGHT, Principal("member", str(ANN)))):
        with pytest.raises(Denied):
            await call
    await w.app.signin.start("claude", BOSS, "test")
    await w.bot.on_message(message(w.room, ANN, f"<@{42}> {RIGHT}"))  # a member's code is not handed over either
    assert w.app.signin.waiting("claude")


async def test_wrong_and_incomplete_codes(w):
    await w.app.signin.start("claude", BOSS, "test")
    with pytest.raises(ValueError, match="whole code"):
        await w.app.signin.submit("claude", "right-code", BOSS)
    with pytest.raises(ValueError, match="whole code"):
        await w.app.signin.submit("claude", RIGHT + "\nrm -rf /", BOSS)
    assert "wasn't accepted" in await w.app.signin.submit("claude", WRONG, BOSS)
    with pytest.raises(ValueError, match="no longer open"):
        await w.app.signin.submit("claude", RIGHT, BOSS)


async def test_a_code_sent_as_a_message_is_used_and_not_kept(w):
    await w.app.signin.start("claude", BOSS, "test")
    await w.bot.on_message(message(w.dm, OWNER, RIGHT))
    assert "signed in to Claude again" in w.dm.texts()[-1]
    assert w.app.db.scalar("SELECT COUNT(*) FROM messages") == 0 and "right-code" not in everything_stored(w.app)


async def test_a_new_attempt_replaces_the_old_and_stopping_leaves_nothing(w):
    await w.app.signin.start("claude", BOSS, "test")
    old = w.app.signin.attempts["claude"].proc
    await w.app.signin.start("claude", BOSS, "test")
    new = w.app.signin.attempts["claude"].proc
    assert old.returncode is not None and new.returncode is None
    await w.app.signin.stop()
    assert new.returncode is not None and not w.app.signin.attempts


async def test_chatgpt_shows_a_code_and_reports_by_itself(world, fake_codex):  # noqa: F811
    fake_codex.scenario(account=None)
    w = await world(chatgpt=fake_codex.provider)
    assert not w.app.signin.prompt("chatgpt")  # never set up, so it does not nag
    shown = await w.bot.signin_start("chatgpt", BOSS, "test")
    assert "ABCD-EFGH5" in shown["text"] and shown["buttons"][0]["url"] == "https://auth.openai.com/codex/device"
    task = w.app.signin.attempts["chatgpt"].task
    (fake_codex.folder / "approved").touch()
    await asyncio.wait_for(task, 10)
    await w.bot.flush()
    assert "signed in to ChatGPT again" in w.dm.texts()[-1] and (await w.app.router.health("chatgpt")).ok
    assert w.app.signin.prompt("chatgpt")


def test_only_the_providers_own_pages_are_passed_on():
    provider = NS(login_hosts=("claude.com", "claude.ai"))
    for url, good in (("https://claude.com/x", True), ("https://a.claude.ai/x", True), ("https://claude.com.evil.org/x", False), ("https://evilclaude.com/x", False)):
        attempt = NS(output=f"visit: {url} \nPaste code", provider="claude", url="", needs_code=False, user_code="")
        assert SignIn._ready(None, attempt, provider) is good, url


async def test_the_dashboard_needs_a_session_and_works(w):
    import httpx

    from castellan.web.api import create_api
    from castellan.web.auth import hash_password
    w.app.cfg.secrets.set("DASHBOARD_PASSWORD_HASH", hash_password("correct horse"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_api(w.app)), base_url="http://localhost:8787", headers={"X-Castellan": "1"}) as web:
        assert (await web.post("/api/signin/claude")).status_code == 401
        await web.post("/api/login", json={"password": "correct horse"})
        flow = (await web.post("/api/signin/claude")).json()
        assert flow["needs_code"] and flow["url"].startswith("https://claude.com/")
        assert "signed in" in (await web.post("/api/signin/claude/code", json={"code": RIGHT})).json()["message"]
        assert (await web.post("/api/signin/ollama")).status_code == 400


async def test_a_fallback_answer_still_asks_for_the_sign_in(w):
    await w.app.heartbeat.beat()
    await w.app.heartbeat.beat()
    await w.bot.flush()
    assert sum("Sign in to Claude" in (m.embed.title or "") for m in w.dm.sent if m.embed) == 1


def test_buttons_survive_a_restart():
    view = buttons_view([{"label": "Sign in", "id": "signin:claude:start", "style": "primary"}, {"label": "Open", "url": "https://claude.com/"}])
    assert isinstance(view.children[0], SignInButton) and view.children[0].item.custom_id == "signin:claude:start" and view.timeout is None
    assert SignInButton.__discord_ui_compiled_template__.fullmatch("signin:chatgpt:code")

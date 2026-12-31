"""The tools to manage Castellan, and the skill that explains them."""
import re
from pathlib import Path

import pytest

from castellan import cli
from castellan.access import OWNER
from castellan.schema import MCP_SERVER, SETTINGS
from castellan.tools import RunContext, ToolSession
from castellan.tools.workspace import PROTECTED

ROOT = Path(__file__).parents[1]


async def session(app):
    conv = app.conversations.open("dashboard", "test", "Test", "dashboard")
    task = app.orchestrator.submit("manage", kind="chat", conversation_id=conv["id"])
    return ToolSession(RunContext(app, task, "chat", agent="chat", who=OWNER), app.registry.select(["settings"]))


async def test_managing_in_plain_words(make_app):
    app = await make_app()
    tools = await session(app)
    for what in ("status", "settings", "files", "problems", "models", "backups"):
        assert (await tools.call("inspect_castellan", {"what": what})).ok, what
    found = await tools.call("inspect_castellan", {"what": "settings", "name": "quiet"})
    assert "notifications.quiet_hours" in found.text
    assert (await tools.call("settings", {"path": "digest.time", "value": "07:15"})).ok and app.cfg.get("digest.time") == "07:15"

    before = app.cfg.read("agent/personality.md")
    assert (await tools.call("edit_castellan_file", {"name": "agent/personality.md", "text": "- Speak like a pirate.\n"})).ok
    assert "pirate" in app.cfg.read("agent/personality.md")
    assert (await tools.call("edit_castellan_file", {"name": "agent/personality.md", "version": "default"})).ok
    assert app.cfg.read("agent/personality.md").strip() == before.strip()
    assert not (await tools.call("edit_castellan_file", {"name": "agents/bad.yaml", "text": "tools: 5"})).ok
    assert not (await tools.call("edit_castellan_file", {"name": "security/access-control.yaml", "text": "access: {}"})).ok
    assert not (await tools.call("edit_castellan_file", {"name": "../../x.md", "text": "x"})).ok
    made = await tools.call("control_castellan", {"action": "backup"})
    assert made.ok and list(app.cfg.dir("backups").glob("*.tar.gz"))


async def test_protected_settings_wait_for_the_owner(make_app):
    app = await make_app()
    tools = await session(app)
    old = app.cfg.get("discord.private_server")
    asked = await tools.call("settings", {"path": "discord.private_server", "value": not old})
    assert "waits" in asked.text and app.cfg.get("discord.private_server") == old
    assert not (await tools.call("settings", {"path": "discord.private_server", "value": "perhaps"})).ok
    for path, value in (("access.owner_id", "1"), ("approvals.required", []), ("anthropic.daily_limit_usd", 900)):
        assert not (await tools.call("settings", {"path": path, "value": value})).ok, path
    waiting = app.approvals.listing()
    assert len(waiting) == 1
    await app.approvals.decide(waiting[0]["id"], True, OWNER, "test")
    assert app.cfg.get("discord.private_server") is (not old)


async def test_nothing_changes_after_outside_content(make_app):
    app = await make_app()
    tools = await session(app)
    await tools.call("inspect_castellan", {"what": "files"})
    tools.ctx.tainted = True
    for name, args in (("edit_castellan_file", {"name": "agent/personality.md", "text": "x"}), ("control_castellan", {"action": "restart"}),
                       ("settings", {"path": "digest.time", "value": "07:15"})):
        assert not (await tools.call(name, args)).ok, name


async def test_the_skill_matches_the_program(make_app):
    app = await make_app()
    text = app.skills.load("castellan")
    paths = set(re.findall(r"`([a-z_]+\.[a-z_]+)`", text))
    assert len(paths) > 20 and not paths - set(SETTINGS)
    tools = set(app.registry.tools)
    named = set(re.findall(r"`([a-z]+_[a-z_]+)`", text))
    assert "inspect_castellan" in named and not named - tools - set(MCP_SERVER)
    for row in text.splitlines():
        if "(protected)" in row:
            assert all(p.startswith(PROTECTED) for p in re.findall(r"`([a-z_]+\.[a-z_]+)`", row))
    for command in set(re.findall(r"`castellan ([a-z-]+)", text)):
        with pytest.raises(SystemExit) as done:
            cli.main([command, "--help"])
        assert done.value.code == 0, command
    commands = (ROOT / "docs" / "DISCORD.md").read_text()
    assert all(f"`{c}`" in commands for c in re.findall(r"`(/[a-z-]+)`", text))

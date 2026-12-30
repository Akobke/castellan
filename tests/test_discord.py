import json
from types import SimpleNamespace

import discord
import pytest

from castellan.discord_bot import DiscordBot, split
from tests.conftest import wait_state

OWNER, STRANGER = 111, 666


class Channel:
    def __init__(self, ident=5, broken=None):
        self.id, self.sent, self.broken, self.name = ident, [], broken, "general"

    async def send(self, content=None, embed=None, file=None):
        if self.broken:
            raise self.broken
        self.sent.append(content or (embed and embed.description) or file.filename)


class Client:
    user = SimpleNamespace(id=999)

    def __init__(self, *channels):
        self.channels = {c.id: c for c in channels}

    def get_channel(self, ident):
        return self.channels.get(ident)

    async def fetch_channel(self, ident):
        raise discord.NotFound(SimpleNamespace(status=404, reason="gone"), "gone")

    def get_user(self, ident):
        return SimpleNamespace(dm_channel=self.channels[0])


def message(channel, author=OWNER, text="hi", guild=None, mentions=(), files=()):
    return SimpleNamespace(author=SimpleNamespace(id=author, bot=False), content=text, guild=guild, mentions=list(mentions), channel=channel, attachments=list(files))


async def bot(make_app, *channels, handler=None):
    app = await make_app(handler or (lambda req: "pong"))
    app.configure({"discord.owner_ids": [OWNER]}, "test")
    b = DiscordBot(app)
    b.client = Client(*channels)
    return app, b


async def test_only_the_owner_is_answered(make_app):
    dm = Channel()
    app, b = await bot(make_app, dm)
    await b.on_message(message(dm, STRANGER, "run rm -rf /"))
    assert app.db.scalar("SELECT COUNT(*) FROM tasks") == 0 and dm.sent == []
    assert app.db.one("SELECT * FROM audit WHERE action='unauthorized.message'")["actor"] == f"discord:{STRANGER}"
    await b.on_message(message(dm, OWNER, "ping"))
    task = app.db.one("SELECT id FROM tasks")
    await wait_state(app, task["id"], "completed")
    await b.flush()
    assert dm.sent == ["pong"]


async def test_channels_need_a_mention_or_configuration(make_app):
    room = Channel(7)
    app, b = await bot(make_app, room)
    await b.on_message(message(room, guild=object(), text="chatter"))
    assert app.db.scalar("SELECT COUNT(*) FROM tasks") == 0
    await b.on_message(message(room, guild=object(), text="<@999> hello", mentions=[b.client.user]))
    assert app.db.one("SELECT objective FROM tasks")["objective"] == "hello"
    app.configure({"discord.channel_ids": [7]}, "test")
    await b.on_message(message(room, guild=object(), text="no mention"))
    assert app.db.scalar("SELECT COUNT(*) FROM tasks") == 2


async def test_attachments_reach_the_agent(make_app):
    dm, prompts = Channel(), []
    app, b = await bot(make_app, dm, handler=lambda req: prompts.append(req.messages[-1]["content"]) or "ok")

    async def read():
        return b"a,b\n1,2"
    await b.on_message(message(dm, text="sum this", files=[SimpleNamespace(filename="../../data.csv", size=7, content_type="text/csv", read=read)]))
    await wait_state(app, app.db.one("SELECT id FROM tasks")["id"], "completed")
    path = app.db.one("SELECT path FROM artifacts")["path"]
    assert path in prompts[0] and str(app.cfg.dir("artifacts")) in path and open(path).read().startswith("a,b")


async def test_messages_survive_an_outage_and_a_restart(make_app):
    app, b = await bot(make_app, Channel(0, broken=OSError("network down")))
    app.notify("first")
    app.notify("second")
    await b.flush()
    assert app.db.scalar("SELECT COUNT(*) FROM outbox WHERE status='pending'") == 2
    await app.stop()
    dm = Channel(0)
    app2, b2 = await bot(make_app, dm)
    await b2.flush()
    await b2.flush()
    assert dm.sent == ["first", "second"]


async def test_deleted_channel_falls_back_to_the_owner(make_app):
    dm = Channel(0)
    app, b = await bot(make_app, dm)
    app._outbox("12345", {"text": "result", "title": "", "task_id": "", "kind": "notice", "state": ""})
    await b.flush()
    await b.flush()
    assert dm.sent == ["result"]


async def test_slash_commands_are_registered_and_gated(make_app):
    app, b = await bot(make_app)
    client = b._build()
    tree = client._connection._command_tree
    names = {c.name for c in tree.get_commands()}
    assert {"help", "status", "tasks", "task", "cancel", "pause", "resume", "agents", "model", "models", "memory", "skills", "tools", "heartbeat",
            "restart", "logs"} <= names
    replies = []

    async def say(text, ephemeral):
        replies.append(text)
    stranger = SimpleNamespace(user=SimpleNamespace(id=STRANGER), command=SimpleNamespace(name="restart"), response=SimpleNamespace(send_message=say))
    assert not await tree.interaction_check(stranger) and "not authorized" in replies[0]


async def test_command_texts(make_app):
    app, b = await bot(make_app)
    c = b.commands
    task = app.orchestrator.submit("Check things")
    await wait_state(app, task["id"], "completed")
    for text in (c.help(), await c.status(), c.tasks(), c.task(task["id"]), c.agents(), await c.models(), await c.memory(), await c.memory("x"),
                 c.skills(), c.tools(), await c.heartbeat(), c.logs()):
        assert isinstance(text, str) and text
    assert "claude/haiku" in c.model("claude/haiku", "test")
    with pytest.raises(ValueError):
        c.model("anthropic/opus", "test")


def test_split_balances_code_fences():
    text = "intro\n```python\n" + "\n".join(f"line {i}" for i in range(600)) + "\n```\nend"
    parts = split(text)
    assert len(parts) > 1 and all(len(p) <= 1990 and p.count("```") % 2 == 0 for p in parts)
    assert parts[1].startswith("```python")
    assert split("") == ["(empty)"]

import asyncio
import json
import time
from types import SimpleNamespace as NS

import discord
import pytest

from castellan import discord_commands
from castellan.access import OWNER as BOSS
from castellan.access import Principal
from castellan.discord_bot import DiscordBot, split
from castellan.discord_workspace import PERMISSIONS, invite_url
from castellan.providers.anthropic_api import AnthropicApiProvider
from castellan.surface import SurfaceError
from tests.conftest import wait_state

OWNER, IPAD, ANN, BOB, STRANGER, ME = 111111111111111111, 444444444444444444, 222222222222222222, 333333333333333333, 666666666666666666, 999999999999999999
GUILD = 777777777777777777


def gone(status=404):
    kind = discord.NotFound if status == 404 else discord.Forbidden
    return kind(NS(status=status, reason="gone"), "gone")


class Place:
    """Just enough of a channel to record what the bot does. No network, no gateway."""

    def __init__(self, ident, guild=None, name="general", broken=None, parent=None):
        self.id, self.guild, self._name, self.broken, self.sent = ident, guild, name, broken, []
        self.parent_cat, self.members_added, self.hidden = None, [], False

    name = property(lambda self: self._name)
    category = property(lambda self: self.parent_cat)

    def __repr__(self):
        return f"#{self._name}"

    async def send(self, content=None, embed=None, file=None, view=None):
        if self.broken:
            raise self.broken
        entry = NS(id=len(self.sent) + 1, content=content, embed=embed, file=file, view=view, channel=self, edits=0)
        self.sent.append(entry)

        async def edit(content=None, embed=None, **_):
            entry.content, entry.embed, entry.edits = content or entry.content, embed or entry.embed, entry.edits + 1
        entry.edit = edit
        return entry

    def get_partial_message(self, ident):
        return self.sent[ident - 1]

    async def edit(self, **values):
        self._name = values.get("name", self._name)
        self.parent_cat = values.get("category", self.parent_cat)
        self.archived = values.get("archived", getattr(self, "archived", False))

    async def delete(self):
        del self.guild.channels[self.id]

    async def create_thread(self, name, type=None, reason=None, invitable=True):
        thread = Thread(self.guild.next_id(), self.guild, name)
        thread.parent_id, thread.private = self.id, type == discord.ChannelType.private_thread
        self.guild.channels[thread.id] = thread
        return thread

    async def history(self, after, limit, oldest_first):
        for m in getattr(self, "missed", []):
            if m.id > after.id:
                yield m

    def texts(self):
        return [m.content or (m.embed and m.embed.description) or m.file.filename for m in self.sent]


class Channel(Place, discord.TextChannel):
    def permissions_for(self, role):
        if role.id in (ME, *getattr(self, "let_in", ())):
            return NS(view_channel=True)
        return NS(view_channel=not (self.hidden or self.category and self.category.overwrites))


    async def set_permissions(self, member, view_channel, reason):
        if self.guild.refuses:
            raise gone(403)
        self.let_in = {*getattr(self, "let_in", ()), member.id}


class Thread(Place, discord.Thread):
    owner_id = ME
    parent_id = None

    async def add_user(self, user):
        self.members_added.append(user.id)


class Guild:
    id, name, default_role = GUILD, "Home", discord.Object(GUILD)

    def __init__(self):
        self.channels, self.categories, self.count = {}, [], 10**17
        self.me = discord.Object(ME)
        self.me.guild_permissions = NS(**dict.fromkeys(PERMISSIONS, True))
        self.people, self.refuses = {OWNER: True}, False  # account -> administrator?

    member_count = property(lambda self: len(self.people) + 1)

    async def fetch_member(self, ident):
        if ident not in self.people:
            raise gone()
        return NS(id=ident, guild_permissions=NS(administrator=self.people[ident]))

    text_channels = property(lambda self: [c for c in self.channels.values() if not isinstance(c, Thread)])

    def next_id(self):
        self.count += 1
        return self.count

    def add(self, name, ident=None):
        channel = Channel(ident or self.next_id(), self, name)
        self.channels[channel.id] = channel
        return channel

    def get_channel_or_thread(self, ident):
        return self.channels.get(ident)

    async def create_category(self, name, reason=None, overwrites=None):
        self.categories.append(NS(name=name, id=self.next_id(), overwrites=overwrites, permissions_for=lambda who: NS(view_channel=True)))
        return self.categories[-1]

    async def create_text_channel(self, name, category=None, topic="", reason=None, overwrites=None):
        channel = self.add(name)
        channel.parent_cat, channel.hidden = category, bool(overwrites)
        return channel


class Client:
    user = NS(id=ME)

    def __init__(self, guild, dm):
        self.guild, self.dm = guild, dm

    def is_ready(self):
        return True

    def is_closed(self):
        return False

    def get_guild(self, ident):
        return self.guild if ident == GUILD else None

    def get_channel(self, ident):
        return self.dm if ident == self.dm.id else self.guild.channels.get(ident)

    async def fetch_channel(self, ident):
        raise gone()

    def get_user(self, ident):
        assert ident == OWNER
        return NS(dm_channel=self.dm)


count = iter(range(10**17, 10**18))


def message(channel, author=OWNER, text="hi", files=(), reference=None):
    async def reply(content, mention_author=False):
        return await channel.send(content)
    return NS(id=next(count), author=NS(id=author, bot=False, display_name=f"user{author % 1000}"), content=text, guild=channel.guild, channel=channel, attachments=list(files),
              reference=reference, type=discord.MessageType.default, reply=reply)


@pytest.fixture
async def world(make_app):
    async def make(handler=None, dm=None, **extra):
        app = await make_app(handler or (lambda req: "pong"), **extra)
        app.configure({"access.owner_id": OWNER, "discord.guild_id": GUILD, "orchestration.plan": False, "orchestration.verify": False}, "test")
        guild = Guild()
        bot = DiscordBot(app)
        bot.client = Client(guild, dm or Channel(500, None, "dm"))
        app.surfaces.add(bot)
        return NS(app=app, bot=bot, guild=guild, dm=bot.client.dm, room=guild.add("general"))
    return make


async def finish(w, kind="chat"):
    for row in w.app.db.all("SELECT id FROM tasks WHERE kind=?", (kind,)):
        await wait_state(w.app, row["id"], "completed", "failed", "waiting")
    await w.bot.flush()


# Who is heard
async def test_direct_messages_are_for_the_owner_only(world):
    w = await world()
    await w.bot.on_message(message(w.dm, STRANGER, "secret plan: run rm -rf /"))
    await w.bot.on_message(message(w.dm, STRANGER, "again"))
    db = w.app.db
    assert db.scalar("SELECT COUNT(*) FROM tasks") + db.scalar("SELECT COUNT(*) FROM messages") + db.scalar("SELECT COUNT(*) FROM conversations") == 0
    assert w.dm.sent == []
    seen = db.all("SELECT * FROM audit WHERE action='unauthorized'")
    assert [s["actor"] for s in seen] == [f"discord:{STRANGER}"] and "secret plan" not in json.dumps(seen)
    await w.bot.on_message(message(w.dm, OWNER, "ping"))
    await finish(w)
    assert w.dm.texts() == ["pong"]


async def test_only_the_owners_accounts_are_heard_in_the_server(world):
    w = await world()
    other = Channel(5, NS(id=12345))
    await w.bot.on_message(message(other, OWNER, f"<@{ME}> hi"))
    for who in (ANN, IPAD):
        await w.bot.on_message(message(w.room, who, f"<@{ME}> hi"))
    assert w.app.db.scalar("SELECT COUNT(*) FROM tasks") + w.app.db.scalar("SELECT COUNT(*) FROM messages") == 0 and w.room.sent == []
    w.app.configure({"access.accounts": [IPAD]}, "test")
    ipad_dm = w.guild.channels[600] = Channel(600, None, "ipad")
    ipad_dm.recipient = NS(id=IPAD)
    await w.bot.on_message(message(w.room, IPAD, f"<@{ME}> hi"))
    await w.bot.on_message(message(ipad_dm, IPAD, "hi"))
    await finish(w)
    assert w.room.texts() == ipad_dm.texts() == ["pong"] and w.dm.sent == []  # answered where it was asked
    assert {r["creator"] for r in w.app.db.all("SELECT creator FROM tasks")} == {"owner"}
    ipad_dm.recipient = NS(id=ANN)
    w.app.notifier.queue("600", {"text": "x", "title": "", "task_id": "", "kind": "notice", "state": ""}, private=False)
    await w.bot.flush()
    assert len(ipad_dm.sent) == 1


async def test_what_counts_as_addressed(world):
    w = await world()

    async def heard(text="x", channel=None, reference=None):
        before = w.app.db.scalar("SELECT COUNT(*) FROM tasks")
        await w.bot.on_message(message(channel or w.room, OWNER, text, reference=reference))
        return w.app.db.scalar("SELECT COUNT(*) FROM tasks") > before
    reply = NS(resolved=NS(author=NS(id=ME)))
    thread = await w.room.create_thread("t")
    assert not await heard("chatter") and await heard(f"<@{ME}> x") and await heard(reference=reply) and await heard(channel=thread)
    w.app.configure({"discord.respond_to_mentions": False, "discord.respond_to_replies": False, "discord.respond_in_threads": False, "discord.prefix": "!c "}, "test")
    assert not await heard(f"<@{ME}> x") and not await heard(reference=reply) and not await heard(channel=thread) and await heard("!c do it")
    w.app.configure({"discord.open_channel_ids": [w.room.id]}, "test")
    assert await heard("chatter")
    w.app.configure({"discord.channel_ids": [12345678901234567]}, "test")
    assert not await heard("chatter")


async def test_a_message_seen_twice_runs_once_and_missed_ones_are_caught_up(world):
    w = await world()
    first = message(w.dm, OWNER, "one")
    await w.bot.on_message(first)
    await w.bot.on_message(first)
    assert w.app.db.scalar("SELECT COUNT(*) FROM tasks") == 1
    w.dm.missed = [first, message(w.dm, OWNER, "two, sent while offline")]
    await w.bot._catch_up()
    await w.bot._catch_up()
    assert [r["objective"] for r in w.app.db.all("SELECT objective FROM tasks ORDER BY created")] == ["one", "two, sent while offline"]


async def test_attachments_are_stored_not_run_and_size_limited(world):
    prompts = []
    w = await world(lambda req: prompts.append(req.messages[-1]["content"]) or "ok")

    async def read():
        return b"#!/bin/sh\ntouch /tmp/x"
    files = [NS(filename="../../run.sh", size=7, content_type="text/x-sh", read=read), NS(filename="big.bin", size=10**9, content_type="", read=None)]
    await w.bot.on_message(message(w.dm, text="look", files=files))
    await finish(w)
    row = w.app.db.one("SELECT * FROM artifacts")
    from pathlib import Path
    path = Path(row["path"])
    assert path.is_relative_to(w.app.cfg.dir("artifacts")) and path.stat().st_mode & 0o111 == 0 and row["conversation_id"]
    assert row["id"] in prompts[0] and "big.bin was skipped" in prompts[0]


# Delivery
async def test_messages_survive_an_outage_and_a_restart(world):
    w = await world(dm=Channel(500, None, "dm", broken=OSError("network down")))
    w.app.notify("first")
    w.app.notify("second")
    await w.bot.flush()
    assert w.app.db.scalar("SELECT COUNT(*) FROM outbox WHERE status='pending'") == 2
    await w.app.stop()
    w2 = await world()
    await w2.bot.flush()
    assert w2.dm.texts() == ["first", "second"]


async def test_lost_places_fall_back_to_the_owner_but_never_with_a_members_message(world):
    w = await world()
    payload = {"title": "", "task_id": "", "kind": "notice", "state": ""}
    w.app.notifier.queue("123456789012345678", {**payload, "text": "mine"})
    w.app.notifier.queue("123456789012345678", {**payload, "text": "a member's"}, private=False)
    w.app.notifier.queue("#missing", {**payload, "text": "no such channel"})
    for _ in range(2):
        await w.bot.flush()
    assert w.dm.texts() == ["mine", "no such channel"]
    assert w.app.db.scalar("SELECT COUNT(*) FROM outbox WHERE status='failed'") == 1


async def test_deleting_a_channel_keeps_its_record(world):
    w = await world()
    await w.bot.on_message(message(w.room, OWNER, f"<@{ME}> remember the harbor"))
    await finish(w)
    w.bot.place_deleted(str(w.room.id))
    conv = w.app.conversations.listing(BOSS, "archived")[0]
    assert "harbor" in (w.app.conversations.folder(conv) / "events.jsonl").read_text()
    assert w.app.db.scalar("SELECT COUNT(*) FROM messages") == 2


# Workspace
async def test_setup_is_idempotent_and_stays_in_the_home_server(world):
    w = await world()
    first = await w.bot.setup()
    names = [c.name for c in w.guild.text_channels]
    assert "Created" in first and len(names) == len(set(names)) and {"alerts", "decisions", "agent-activity"} <= set(names)
    before = (len(names), len(w.guild.categories))
    assert "Nothing was missing" in await w.bot.setup() and (len(w.guild.text_channels), len(w.guild.categories)) == before
    assert all(c.hidden or c.category.overwrites for c in w.guild.text_channels if c.name == "alerts")
    w.guild.me.guild_permissions.manage_channels = False
    with pytest.raises(SurfaceError, match="manage channels"):
        await w.bot.setup()
    foreign = Channel(123456789012345678, NS(id=1))

    async def fetch(ident):
        return foreign
    w.bot.client.fetch_channel = fetch
    with pytest.raises(SurfaceError, match="not in the configured server"):
        await w.bot.manage("rename", str(foreign.id), text="x")


async def test_live_pages_are_one_edited_message_in_hidden_channels(world):
    w = await world()
    await w.bot.setup()
    board = next(c for c in w.guild.text_channels if c.name == "task-activity")
    await w.bot.update_pages()
    task = w.app.orchestrator.submit("Count the boats")
    await wait_state(w.app, task["id"], "completed")
    await w.bot.update_pages()
    assert len(board.sent) == 1 and "Count the boats" in board.texts()[0]
    w.app.configure({"discord.private_server": False}, "test")
    board.hidden, board.parent_cat = False, None  # someone opened the channel to everyone
    w.app.orchestrator.submit("Secret work")
    await w.bot.update_pages()
    assert "Secret work" not in str(board.texts())


async def test_shared_decisions_are_posted_and_private_ones_are_not(world):
    w = await world()
    log = w.guild.add("decisions")
    w.app.conversations.decide("Sell the boat", w.bot.place(w.dm, BOSS), "owner")
    await w.bot.flush()
    assert "boat" in log.sent.pop().embed.description  # the server is the owner's own
    w.app.configure({"discord.private_server": False}, "test")
    w.app.conversations.decide("Private: sell the car", w.bot.place(w.dm, BOSS), "owner")
    shared = w.app.conversations.open("discord", str(w.room.id), "team", "channel", "owner", "server")
    w.app.conversations.decide("We paint it red", shared, "owner", "visible in fog")
    await w.bot.flush()
    assert len(log.sent) == 1 and "red" in log.texts()[0] and w.dm.sent == []


def test_invitation_asks_for_no_administrator():
    url = invite_url(1234567890123456, GUILD)
    value = int(url.split("permissions=")[1].split("&")[0])
    assert not discord.Permissions(value).administrator and discord.Permissions(value).manage_channels and f"guild_id={GUILD}" in url


async def test_a_task_gets_its_own_thread_with_status_and_result(world):
    release = asyncio.Event()

    async def model(req):
        await release.wait()
        return "the harbor is mapped"
    w = await world(model)
    conv = w.bot.place(w.room, BOSS)
    task = await w.app.start_task(BOSS, "Map the harbor", conv, title="Map harbor")
    thread = next(c for c in w.guild.channels.values() if isinstance(c, Thread))
    assert thread.name == "task-map-harbor" and thread.members_added == [OWNER] and "Map the harbor" in thread.texts()[0]
    assert w.app.orchestrator.get(task["id"])["conversation_id"] != conv["id"]
    await wait_state(w.app, task["id"], "running")
    await w.bot.update_status_messages()
    await w.bot.update_status_messages()
    assert len(thread.sent) == 2 and "Working" in thread.sent[1].embed.description  # one card, not one per update
    release.set()
    await wait_state(w.app, task["id"], "completed")
    await w.bot.update_status_messages()
    await w.bot.flush()
    assert thread.sent[1].edits == 1 and "Completed" in thread.sent[1].embed.description
    assert thread.texts()[2] == "Task completed. Here is the result.\n\nthe harbor is mapped" and w.room.sent == []


async def test_progress_can_be_silenced_here_only(world):
    async def model(req):
        await asyncio.sleep(30)
    w = await world(model)
    dm = w.bot.place(w.dm, BOSS)
    w.bot.commands.conversation(BOSS, dm, progress="off")
    task = await w.app.start_task(BOSS, "Quiet work", dm)
    await wait_state(w.app, task["id"], "running")
    await w.bot.update_status_messages()
    assert w.dm.sent == []
    assert w.bot.presence_text() == "Running a task"


async def test_project_channel_and_archive_and_delete(world):
    from castellan.tools import workspace

    w = await world()
    conv, project = await workspace.create_place(w.app, BOSS, "RadioTrack", "project", purpose="Track radios")
    channel = w.guild.channels[int(conv["external_id"])]
    assert channel.name == "project-radiotrack" and channel.category.name == "PROJECTS" and conv["project_id"] == project["id"]
    with pytest.raises(ValueError, match="already has the channel"):
        await workspace.create_place(w.app, BOSS, "RadioTrack", "project")
    assert w.bot.place(channel, Principal("member", str(ANN)))["id"] == conv["id"]  # a project channel is one shared conversation
    await workspace.archive_project(w.app, project["id"], "test")
    assert channel.category.name == "ARCHIVE" and w.app.projects.get(project["id"])["status"] == "archived"
    said = await workspace.delete_place(w.app, w.app.conversations.get(conv["id"]), "test", BOSS)
    assert "confirm" in said and channel.id in w.guild.channels
    await w.app.approvals.decide(w.app.approvals.listing()[0]["id"], True, BOSS, "test")
    assert channel.id not in w.guild.channels and w.app.conversations.get(conv["id"])
    with pytest.raises(ValueError):
        await workspace.create_place(w.app, Principal("member", str(ANN)), "Mine", "channel")


# Commands and buttons
def interaction(user, guild=GUILD):
    replies = []

    async def say(text=None, ephemeral=False, **_):
        replies.append(text)

    async def nothing(**_):
        pass
    return NS(user=NS(id=user, display_name="u"), guild_id=guild, guild=NS(id=guild) if guild else None, extras={}, type=discord.InteractionType.application_command,
              command=NS(name="logs"), response=NS(send_message=say, defer=nothing), followup=NS(send=say), channel=None, replies=replies)


async def test_slash_commands_are_registered_and_gated(world):
    w = await world()
    tree = discord.app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))
    home = discord.Object(GUILD)
    discord_commands.register(w.bot, tree)
    discord_commands.register(w.bot, tree, home)
    names = {c.name for c in tree.get_commands(guild=home)}
    assert set("help status tasks task task-list task-cancel task-pause task-resume agents agent-status model models memory recall conversation conversations new-thread "
               "new-channel summarize archive heartbeat system logs usage providers queue provider-set provider-enable-api provider-disable-api routing config setup".split()) <= names
    assert all(c.allowed_contexts.guild is False for c in tree.get_commands())
    for user, guild in ((STRANGER, None), (OWNER, 5), (ANN, None), (ANN, GUILD)):
        i = interaction(user, guild)
        assert not await tree.interaction_check(i) and "not available" in i.replies[0]

    async def call(name, user, /, **options):
        i = interaction(user)
        i.channel = w.room
        assert await tree.interaction_check(i)
        await tree.get_command(name, guild=home).callback(i, **options)
        return i.replies[0]
    for name in ("status", "tasks", "task-list", "queue", "help", "conversation", "conversations", "projects", "models", "agents", "memory", "decisions"):
        assert not (await call(name, OWNER)).startswith("⚠️"), name
    for name in ("system", "usage", "providers", "routing", "skills", "tools", "logs", "digest", "approvals", "config", "notifications", "heartbeat"):
        assert not (await call(name, OWNER)).startswith("⚠️"), name


async def test_approval_buttons_work_for_the_owner_only_and_once(world):
    w = await world()
    w.app.cfg.secrets.set("ANTHROPIC_API_KEY", "sk-ant-test-000000")
    w.app.providers["anthropic"] = AnthropicApiProvider(w.app.cfg, w.app.db)
    ask = w.app.request_api_billing(BOSS, "test")
    await w.bot.flush()
    assert "billed per token" in w.dm.texts()[0] and w.dm.sent[0].view is not None

    def click(user):
        i = interaction(user, None if user == OWNER else GUILD)

        async def edit(**_):
            pass
        i.message, i.edit_original_response = NS(embeds=[discord.Embed()]), edit
        return i
    await w.bot.decide(click(ANN), ask["id"], True)
    assert w.app.providers["anthropic"].authorization() is None
    assert w.app.approvals.get(ask["id"])["state"] == "pending"
    await w.bot.decide(click(OWNER), ask["id"], False)
    assert w.app.approvals.get(ask["id"])["state"] == "declined"
    assert "Already declined" in await w.app.approvals.decide(ask["id"], True, BOSS, "test")


def test_split_balances_code_fences():
    text = "intro\n```python\n" + "\n".join(f"line {i}" for i in range(600)) + "\n```\nend"
    parts = split(text)
    assert len(parts) > 1 and all(len(p) <= 1990 and p.count("```") % 2 == 0 for p in parts)
    assert parts[1].startswith("```python")
    assert split("") == ["(empty)"]


# Notifications
async def test_quiet_hours_severity_routes_and_digest(world, monkeypatch):
    w = await world()
    alerts = w.guild.add("alerts")
    now = time.localtime()
    start, end = f"{(now.tm_hour - 1) % 24:02d}:00", f"{(now.tm_hour + 2) % 24:02d}:00"
    w.app.configure({"notifications.quiet_hours": f"{start}-{end}", "notifications.routes.discovery": ["dm", "#alerts"]}, "test")
    w.app.notify("found something", event="discovery")
    w.app.notify("disk is failing", event="discovery", severity="critical")
    w.app.notify("trivia", event="discovery", severity="low")
    await w.bot.flush()
    assert w.dm.texts() == alerts.texts() == ["disk is failing"]
    w.app.configure({"notifications.quiet_hours": "", "digest.enabled": True, "digest.time": "00:00"}, "test")
    task = await w.app.start_task(BOSS, "Paint the lighthouse", None)
    await wait_state(w.app, task["id"], "completed")
    w.app.notifier.maintain()
    w.app.notifier.maintain()
    digests = [r for r in w.app.db.all("SELECT payload FROM outbox") if "Digest for" in r["payload"]]
    assert len(digests) == 1 and "Paint the lighthouse" in digests[0]["payload"]


# A notebook
async def test_notes_are_collected_by_topic_and_found_again(world):
    w = await world()

    async def writes(req):
        say = str(req.messages[-1]["content"])
        if "write" in say:
            return (await req.tools.call("note", {"text": f"The pump needs oil. {say[-3:]}", "topic": "Garden pump"})).text
        return (await req.tools.call("note", {"text": "x", "channel": "thinking"})).text
    w.app.providers["claude"].handler = writes
    for text in ("write one", "write two"):
        w.app.receive(w.bot.place(w.dm, BOSS), text)
        await finish(w)
    notes = next(c for c in w.guild.text_channels if c.name == "notes")  # made when it was first needed
    threads = [c for c in w.guild.channels.values() if isinstance(c, Thread)]
    assert len(threads) == 1 and threads[0].name == "Garden pump" and threads[0].parent_id == notes.id and len(threads[0].sent) == 2
    assert "Written down" in w.dm.texts()[0]
    found = await w.app.conversations.search(BOSS, "garden pump oil")
    assert any(c["title"] == "Garden pump" for c in found)
    await w.bot.on_message(message(threads[0], OWNER, "thanks"))  # an answer in the thread continues there
    await finish(w)
    assert "automatically" in threads[0].texts()[-1]
    del w.guild.channels[notes.id]
    with pytest.raises(SurfaceError, match="was deleted"):  # the owner's choice stands
        await w.bot.standard_channel("notes")
    with pytest.raises(SurfaceError, match="no channel"):
        await w.bot.standard_channel("nonsense")


async def test_thoughts_are_shown_while_working_without_the_answer(world):
    async def model(req):
        req.on_event("message_end", "The pump is quiet, so I check the fuse first.")
        await req.tools.call("recall", {"query": "fuse"})
        req.on_event("message_end", "The key is sk-ant-api03-" + "a" * 40)
        await req.tools.call("recall", {"query": "key"})
        req.on_event("message_end", "It was the fuse.")
        return "It was the fuse."
    w = await world(model)
    w.app.configure({"access.accounts": [IPAD]}, "test")
    with w.app.bus.subscribe() as queue:
        w.app.receive(w.bot.place(w.dm, BOSS), "why is the pump off?")
        await finish(w)
        while not queue.empty():
            w.bot.thinking.hear(queue.get_nowait())
    await w.bot.thinking.show()
    await w.bot.thinking.show()
    thoughts = next(c for c in w.guild.text_channels if c.name == "thinking")
    text = thoughts.texts()[0]
    assert len(thoughts.sent) == 1 and "check the fuse first" in text and "recall" in text and "It was the fuse." not in text and "aaaa" not in text
    assert thoughts.hidden or thoughts.category.overwrites
    assert w.bot.thinking.work == {}


async def test_no_thoughts_where_others_could_read_them_or_when_turned_off(world):
    async def model(req):
        req.on_event("message_end", "A private thought.")
        await req.tools.call("recall", {"query": "x"})
        return "done"
    w = await world(model)
    room = w.guild.add("thinking")
    for changes in ({"discord.private_server": False}, {"discord.private_server": True, "workspace.thinking_channel": ""}):
        w.app.configure(changes, "test")
        with w.app.bus.subscribe() as queue:
            w.app.receive(w.bot.place(w.dm, BOSS), "hm")
            await finish(w)
            while not queue.empty():
                w.bot.thinking.hear(queue.get_nowait())
        await w.bot.thinking.show()
    assert room.sent == [] and w.bot.thinking.work == {}


async def test_the_agent_is_told_about_its_notebook_only_in_a_private_server(world):
    w = await world()
    for private in (True, False):
        w.app.configure({"discord.private_server": private}, "test")
        await w.bot.on_message(message(w.room, OWNER, f"<@{ME}> hi"))
        await finish(w)
    first, second = [c for c in w.app.providers["claude"].calls if not c.schema][-2:]
    assert "# Your notebook" in first.system and "#thinking" in first.system and "# Your notebook" not in second.system


async def test_later_accounts_see_hidden_channels_and_strangers_are_reported(world):
    w = await world()
    await w.bot.setup()
    hidden = next(c for c in w.guild.text_channels if c.name == "alerts")
    w.guild.people |= {IPAD: False, ANN: False}
    w.app.configure({"access.accounts": [IPAD]}, "test")
    w.guild.refuses = True
    await w.bot.look_around()
    await w.bot.look_around()
    await w.bot.flush()
    said = " ".join(t for c in (w.dm, hidden) for t in c.texts())
    assert "cannot see these channels" in said and "alerts" in said and said.count("1 other account is") == 1
    w.guild.refuses = False
    await w.bot.look_around()
    assert hidden.let_in == {IPAD}


async def test_a_request_decided_elsewhere_shows_its_outcome_and_loses_its_buttons(world):
    w = await world()
    ask = w.app.approvals.request("archive_project", "Archive x", "Details", {"project": "none"}, "agent")
    await w.bot.flush()
    await w.bot.show_decisions()
    message = w.dm.sent[-1]
    assert message.view is not None and not message.edits
    await w.app.approvals.decide(ask["id"], False, BOSS, "dashboard")
    await w.bot.show_decisions()
    await w.bot.show_decisions()
    assert message.edits == 1 and message.embed.fields[0].value == "Declined. Nothing was changed." and message.embed.description == "Details"


async def test_a_long_code_block_stays_one_across_the_first_message(world):
    w = await world()
    w.app.notify("Look:\n```\n" + "\n".join(f"line {n}" for n in range(900)) + "\n```", title="Long", event="approval", severity="high")
    await w.bot.flush()
    first, *rest = [m.embed.description if m.embed else m.content for m in w.dm.sent]
    assert rest and all(t.count("```") == 2 for t in (first, *rest)) and len(first) <= 3900
    assert all(sum(t.split("\n").count(f"line {n}") for t in (first, *rest)) == 1 for n in range(900))

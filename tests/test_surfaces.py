"""Several chat platforms at once, simulated: a server like Discord, and a messenger that has only direct messages."""
import json
import os
import time

import pytest

from castellan import surface as surfaces
from castellan import verify
from castellan.access import OWNER
from castellan.surface import Gone, Surface
from castellan.tools import workspace
from tests.conftest import wait_state


class Fake(Surface):
    def __init__(self, app, name, can=(), ready=True, online=True):
        self.app, self.name, self.label, self.can = app, name, name.capitalize(), frozenset(can)
        self.ready, self.online, self.got, self.gone, self.error, self.threads = ready, online, [], set(), None, []
        self.state = "connected" if online else "disconnected"

    def configured(self):
        return self.ready

    def connected(self):
        return self.ready and self.online

    async def send(self, target, payload):
        if self.error:
            raise self.error
        if target in self.gone:
            raise Gone(f"there is no {target}")
        self.got.append((target, payload["text"] or payload.get("file")))

    async def create_thread(self, channel_id, name, opening, private=False):
        self.threads.append(name)
        return f"thread{len(self.threads)}"

    def link(self, conversation):
        return f"{self.name}://{conversation['external_id']}"


@pytest.fixture
def two(make_app, monkeypatch):
    async def make(server=True, messenger=True, direct=("discord",), handler=None, **extra):
        monkeypatch.setitem(surfaces.PLATFORMS, "messenger", ("Messenger", lambda cfg: messenger))
        app = await make_app(handler or (lambda req: "pong"), **extra)
        app.configure({"orchestration.plan": False, "orchestration.verify": False, "notifications.direct_messages": list(direct)}, "test")
        return app, app.surfaces.add(Fake(app, "discord", ("channels", "threads"), server)), app.surfaces.add(Fake(app, "messenger", (), messenger))
    return make


async def deliver(app):
    app.notifier.settle()
    for surface in app.surfaces:
        if surface.connected():
            await surface.flush()


def waiting(app):
    return app.db.scalar("SELECT COUNT(*) FROM outbox WHERE status='pending'")


async def test_answers_go_to_the_platform_of_their_conversation(two):
    app, server, messenger = await two()
    for name in ("discord", "messenger"):
        task = app.receive(app.conversation(name, f"{name}-dm"), f"hello {name}")
        await wait_state(app, task["id"], "completed")
    await deliver(app)
    assert [t for t, _ in server.got] == ["discord-dm"] and [t for t, _ in messenger.got] == ["messenger-dm"]
    dashboard = app.receive(app.conversation("dashboard", "owner"), "hello there")
    await wait_state(app, dashboard["id"], "completed")
    assert not waiting(app)


async def test_files_questions_and_waiting_go_there_too(two, tmp_path):
    app, server, messenger = await two()
    conv = app.conversation("messenger", "m")
    task = app.receive(conv, "hello")
    await wait_state(app, task["id"], "completed")
    await deliver(app)
    messenger.got.clear()
    (tmp_path / "a.txt").write_text("x")
    app.send_file(tmp_path / "a.txt", "the file", task)
    app.db.update("tasks", {"id": task["id"]}, kind="task")
    task = app.orchestrator.get(task["id"])
    app.report_resume(task, "claude")
    app.ask(task, "Which colour?")
    await deliver(app)
    texts = [text for target, text in messenger.got if target == "m"]
    assert texts[0] == "the file" and "available again" in texts[1] and "Which colour?" in texts[2]
    assert [t for t, _ in server.got] == [""]  # the question also goes to the direct messages, which are on the other platform


@pytest.mark.parametrize("direct,expected", [(["discord"], (1, 0)), (["messenger"], (0, 1)), (["discord", "messenger"], (1, 1))])
async def test_the_owner_chooses_where_direct_messages_go(two, direct, expected):
    app, server, messenger = await two(direct=direct)
    app.notify("The backup is done", event="discovery")
    await deliver(app)
    assert (len(server.got), len(messenger.got)) == expected and not waiting(app)


async def test_a_result_is_not_repeated_where_it_was_asked_for(two):
    app, server, messenger = await two(direct=["discord", "messenger"])
    app.configure({"notifications.routes": {**app.cfg.get("notifications.routes"), "task_completed": ["thread", "dm"]}}, "test")
    task = await app.start_task(OWNER, "Count the ships", app.conversation("messenger", "m"))
    await wait_state(app, task["id"], "completed")
    await deliver(app)
    assert [t for t, _ in messenger.got] == ["m"]
    assert [t for t, _ in server.got] == [""] and "messenger://m" in server.got[0][1]


async def test_only_a_platform_with_threads_gets_one_for_a_task(two):
    app, server, messenger = await two()
    here = app.conversations.open("discord", "5:owner", "#general", "channel", "owner")
    there = app.conversations.open("messenger", "5", "group", "channel", "owner")
    placed = await app.start_task(OWNER, "Count the ships", here)
    kept = await app.start_task(OWNER, "Count the ships", there)
    assert len(server.threads) == 1 and not messenger.threads
    assert app.conversations.get(placed["conversation_id"])["external_id"] == "thread1" and kept["conversation_id"] == there["id"]


async def test_channels_belong_to_the_server_wherever_the_owner_writes(two):
    app, server, messenger = await two()
    conv = app.conversation("messenger", "m")
    with pytest.raises(ValueError, match="name the server channel"):
        await workspace.continue_in_thread(app, OWNER, conv, "Ships", "Which ships are in?")
    new = await workspace.continue_in_thread(app, OWNER, conv, "Ships", "Which ships are in?", "77")
    assert new["channel"] == "discord" and server.threads
    app.notifier.queue("#alerts", {"text": "disk", "title": "", "task_id": "", "kind": "notice", "state": ""})
    await deliver(app)
    assert server.got == [("#alerts", "disk")] and not messenger.got


async def test_without_the_server_important_messages_reach_the_owner_and_the_rest_is_dropped(two):
    app, server, messenger = await two(server=False)
    app.notify("The disk is a little fuller", event="system")
    app.notify("The disk is full", event="system", severity="high")
    app.approvals.request("protected_setting", "Change a setting", "Details", {"path": "x", "value": 1}, "agent")
    old = app.conversations.open("discord", "9", "old thread", "thread", "owner")
    app.notifier.queue(old["external_id"], {"text": "the result", "title": "Ships", "task_id": "", "kind": "task", "state": "completed"}, channel="discord")
    await deliver(app)
    assert [text for _, text in messenger.got] == ["The disk is full", "Details", "the result"] and {t for t, _ in messenger.got} == {""}
    row = app.db.one("SELECT * FROM outbox WHERE status<>'sent'")
    assert (row["status"], row["error"]) == ("dropped", "Discord is not set up") and "a little fuller" in row["payload"]


async def test_with_no_platform_nothing_waits_and_nothing_arrives_later(two):
    app, server, messenger = await two(server=False, messenger=False)
    app.notify("The disk is full", severity="critical")
    assert waiting(app) == 1  # a moment without settings, as when a token is replaced, loses nothing
    await deliver(app)
    assert not waiting(app)
    messenger.ready = True
    await deliver(app)
    assert not messenger.got


async def test_a_disconnected_platform_keeps_its_messages_for_a_day(two):
    app, server, messenger = await two()
    server.online = False
    app.notify("small", event="discovery")
    app.notify("big", severity="high", event="discovery")
    await deliver(app)
    assert waiting(app) == 2 and not messenger.got
    app.db.execute("UPDATE outbox SET created=created-?", (90000,))
    await deliver(app)
    assert messenger.got == [("", "big")] and waiting(app) == 1
    server.online = True
    await deliver(app)
    assert server.got == [("", "small")] and not waiting(app)


async def test_a_message_for_both_is_not_sent_twice_after_an_outage(two):
    app, server, messenger = await two(direct=["discord", "messenger"])
    server.online = False
    app.notify("big", severity="high", event="discovery")
    await deliver(app)
    app.db.execute("UPDATE outbox SET created=created-?", (90000,))
    await deliver(app)
    assert messenger.got == [("", "big")] and not waiting(app)


async def test_an_outage_on_one_does_not_hold_up_the_other(two):
    app, server, messenger = await two(direct=["discord", "messenger"])
    server.error = OSError("no route")
    for text in ("one", "two"):
        app.notify(text, event="discovery")
    await deliver(app)
    assert [t for _, t in messenger.got] == ["one", "two"] and waiting(app) == 2
    server.error = None
    await deliver(app)
    assert [t for _, t in server.got] == ["one", "two"]


async def test_a_lost_place_goes_to_the_direct_messages_the_owner_chose(two):
    app, server, messenger = await two(direct=["messenger"])
    server.gone.add("#alerts")
    app.notify("disk", event="system")
    await deliver(app)
    await deliver(app)
    assert messenger.got == [("", "disk")] and not waiting(app)


async def test_quiet_hours_survive_the_change_of_platform(two):
    app, server, messenger = await two(server=False)
    app.notifier.queue("#alerts", {"text": "later", "title": "", "task_id": "", "kind": "notice", "state": "failed"}, not_before=time.time() + 3600)
    await deliver(app)
    assert not messenger.got and waiting(app) == 1


async def test_verify_asks_every_platform_that_is_set_up(two, capsys):
    app, *_ = await two()
    file = app.cfg.dir("run") / "status.json"
    state = {"pid": os.getpid(), "commit": verify.commit(), "discord": "off", "discord_connected": False}
    file.write_text(json.dumps({**state, "platforms": {"messenger": {"state": "the token was rejected", "connected": False}}}))
    assert verify.platform(app.cfg, "messenger")[1:] == (False, "the token was rejected") and not verify.connected(app.cfg, verify.pulse(app.cfg))
    assert verify.discord(app.cfg)[1:] == (True, "not configured")
    file.write_text(json.dumps({**state, "platforms": {"messenger": {"state": "connected", "connected": True}}}))
    assert verify.platform(app.cfg, "messenger")[1] and verify.connected(app.cfg, verify.pulse(app.cfg))
    file.write_text(json.dumps(state))  # written by an earlier version
    assert not verify.platform(app.cfg, "messenger")[1]


async def test_the_setting_accepts_only_platforms_that_exist(make_app):
    app = await make_app(start=False)
    for value in (["telepathy"], []):
        with pytest.raises(ValueError):
            app.configure({"notifications.direct_messages": value}, "test")
    assert app.cfg.get("notifications.direct_messages") == ["discord"]

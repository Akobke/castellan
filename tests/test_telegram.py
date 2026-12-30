"""Telegram against a fake Bot API: no account, no network. The fake keeps updates until a later offset is asked for, like the real one."""
import asyncio
import json
import logging
import re
import time

import httpx
import pytest

from castellan import doctor, log, pairing
from castellan.access import OWNER as WHO
from castellan.telegram_api import Api, TelegramError
from castellan.telegram_bot import TelegramBot
from castellan.telegram_text import parts, plain, size, to_html
from tests.conftest import wait_state
from tests.test_surfaces import Fake

TOKEN = "123456789:AAFakeFakeFakeFakeFakeFakeFakeFakeFake"
ME, STRANGER = 4242424242, 666


class FakeApi:
    """The server's side. `fail` maps a method to a list of answers to give first: (code, description, parameters) or an exception."""

    def __init__(self):
        self.updates, self.calls, self.fail, self.files = [], [], {}, {}
        self.next_update, self.next_message, self.info = 100, 1, {"id": 123456789, "username": "castellan_test_bot", "can_join_groups": True}
        self.webhook = ""

    async def __call__(self, request):
        await asyncio.sleep(0.002)  # like a network, so a polling loop leaves room for others
        path = request.url.path
        assert f"bot{TOKEN}/" in path
        if path.startswith("/file/"):
            return httpx.Response(200, content=self.files[path.rpartition("/")[2]])
        method = path.rpartition("/")[2]
        if request.headers["content-type"].startswith("application/json"):
            values = json.loads(request.content)
        else:
            body = request.content.decode("latin-1")
            values = dict(re.findall(r'name="(\w+)"\r\n(?:[^\r]+\r\n)*?\r\n(.*?)\r\n--', body, re.S))
            values |= {"file": re.search(r'name="(\w+)"; filename="([^"]+)"', body).groups()}
        if self.fail.get(method):
            answer = self.fail[method].pop(0)
            if isinstance(answer, Exception):
                raise answer
            if answer:
                code, text, *more = answer
                return httpx.Response(code, json={"ok": False, "error_code": code, "description": text, "parameters": more[0] if more else {}})
        self.calls.append((method, values))
        return httpx.Response(200, json={"ok": True, "result": getattr(self, method, lambda v: True)(values)})

    def getMe(self, values):
        return self.info

    def getWebhookInfo(self, values):
        return {"url": self.webhook}

    def getUpdates(self, values):
        self.updates = [u for u in self.updates if u["update_id"] >= values.get("offset", 0)]
        return self.updates

    def sendMessage(self, values):
        assert 0 < size(re.sub(r"<[^>]+>", "", values["text"])) <= 4096
        self.next_message += 1
        return {"message_id": 1000 + self.next_message}

    sendPhoto = sendDocument = lambda self, values: {"message_id": 5000}

    def getFile(self, values):
        return {"file_path": f"documents/{values['file_id']}"}

    # The people's side
    def add(self, **update):
        self.next_update += 1
        self.updates.append({"update_id": self.next_update, **update})

    def write(self, text="", user=ME, chat=None, **more):
        self.next_message += 1
        body = {"text": text} if text else {}
        self.add(message={"message_id": self.next_message, "from": {"id": user, "is_bot": False, "first_name": "Kim", "username": "owner"},
                          "chat": chat or {"id": user, "type": "private"}, "date": 0, **body, **more})
        return self.next_message

    def press(self, data, user=ME, message=7):
        self.add(callback_query={"id": f"q{self.next_update}", "from": {"id": user}, "data": data,
                                 "message": {"message_id": message, "chat": {"id": user, "type": "private"}}})

    def sent(self, method="sendMessage"):
        return [v for m, v in self.calls if m == method]

    def texts(self):
        return [v["text"] for v in self.sent()]


@pytest.fixture
def world(make_app):
    async def make(handler=None, paired=True, api=None, start=True, **extra):
        app = await make_app(handler or (lambda req: "pong"), start=start, **extra)
        app.cfg.secrets.set("TELEGRAM_TOKEN", TOKEN)
        app.configure({"access.telegram_id": ME if paired else 0, "orchestration.plan": False, "orchestration.verify": False}, "test")
        api = api or FakeApi()
        bot = app.surfaces.add(TelegramBot(app, httpx.MockTransport(api), poll=0))
        bot.api, bot._bot = Api(TOKEN, httpx.MockTransport(api)), api.info["id"]
        return app, bot, api
    return make


async def finish(app, bot, kind="chat"):
    for row in app.db.all("SELECT id FROM tasks WHERE kind=?", (kind,)):
        await wait_state(app, row["id"], "completed", "failed", "waiting")
    await bot.flush()


async def until(check, seconds=5):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.02)


# Chat
async def test_a_message_is_answered_with_history(world):
    app, bot, api = await world(lambda req: f"heard {len(app.providers['claude'].calls)}")
    api.write("hello")
    await bot.poll()
    await finish(app, bot)
    api.write("and again")
    await bot.poll()
    await finish(app, bot)
    assert [v["chat_id"] for v in api.sent()] == [ME, ME] and api.texts() == ["heard 1", "heard 2"]
    conv = app.conversations.find("telegram", str(ME))
    assert conv["kind"] == "dm" and app.conversations.is_private(conv)
    assert app.db.scalar("SELECT COUNT(*) FROM messages WHERE conversation_id=?", (conv["id"],)) == 4


async def test_strangers_and_groups_get_no_answer_and_leave_no_trace(world):
    app, bot, api = await world()
    api.write("let me in", user=STRANGER)
    api.write("/status", user=STRANGER)
    api.write("hello", user=ME, chat={"id": -100, "type": "group"})
    api.write("hello", user=ME, chat={"id": -200, "type": "supergroup"})
    api.write("owner", user=STRANGER, chat={"id": ME, "type": "private"})
    api.press("approval:x:yes", user=STRANGER)
    await bot.poll()
    await bot.flush()
    assert [m for m, _ in api.calls] == ["getUpdates"]
    assert not app.db.scalar("SELECT COUNT(*) FROM messages") and not app.db.scalar("SELECT COUNT(*) FROM tasks")
    kept = json.dumps(app.db.all("SELECT * FROM audit"))
    assert "telegram:666" in kept and "let me in" not in kept
    assert not app.db.scalar("SELECT COUNT(*) FROM conversations")


async def test_before_pairing_nobody_is_served(world):
    app, bot, api = await world(paired=False)
    for user in (ME, STRANGER):
        api.write("hello", user=user)
        api.write("/start", user=user)
    await bot.poll()
    assert [m for m, _ in api.calls] == ["getUpdates"] and not app.db.scalar("SELECT COUNT(*) FROM tasks") and not bot.connected()


# Pairing
@pytest.mark.parametrize("form", ["{}", "/start {}", "lower"])
async def test_the_right_code_pairs_once(world, form):
    app, bot, api = await world(paired=False)
    code = pairing.open_code(app.db)
    assert code not in json.dumps(app.db.all("SELECT * FROM settings"))
    text = code.lower().replace("-", "") if form == "lower" else form.format(code)
    api.write(text)
    await bot.poll()
    assert app.cfg.get("access.telegram_id") == ME and pairing.state(app.db)["done"] == {"id": ME, "name": "Kim"}
    await bot.poll()
    await bot.flush()
    assert "Paired" in api.texts()[0]
    api.write(code, user=STRANGER)
    await bot.poll()
    assert app.cfg.get("access.telegram_id") == ME and len(api.sent()) == 1


async def test_a_code_ends_after_wrong_tries_and_after_ten_minutes(world):
    app, bot, api = await world(paired=False)
    code = pairing.open_code(app.db)
    api.write("just talking")
    for _ in range(5):
        api.write("AAAA-AAAA", user=STRANGER)
    api.write(code)
    await bot.poll()
    assert app.cfg.get("access.telegram_id") == 0 and pairing.state(app.db)["tries"] == 5 and not api.sent()
    code = pairing.open_code(app.db)
    app.db.set_setting(pairing.KEY, {**app.db.setting(pairing.KEY), "expires": time.time() - 1})
    api.write(code)
    await bot.poll()
    assert app.cfg.get("access.telegram_id") == 0


async def test_a_group_cannot_pair_and_a_new_pairing_replaces_the_old_one(world):
    app, bot, api = await world()
    other = app.surfaces.add(Fake(app, "discord", ("channels", "threads")))
    code = pairing.open_code(app.db)
    api.write(code, user=777, chat={"id": -5, "type": "group"})
    await bot.poll()
    assert app.cfg.get("access.telegram_id") == ME
    api.write(code, user=777)
    await bot.poll()
    assert app.cfg.get("access.telegram_id") == 777
    await other.flush()
    assert "can now give me orders" in other.got[0][1]
    api.write("hello", user=ME)
    await bot.poll()
    assert not app.db.scalar("SELECT COUNT(*) FROM tasks")


async def test_the_agent_cannot_change_who_is_paired(world):
    from castellan.tools.workspace import NEVER, PROTECTED

    assert "access.telegram_id" in NEVER and "access.telegram_id".startswith(PROTECTED) and "telegram.enabled".startswith(PROTECTED)


# Restarts
async def test_a_restart_neither_loses_nor_repeats_a_message(world):
    app, bot, api = await world()
    api.write("first")
    await bot.poll()
    await finish(app, bot)
    await app.stop()
    api.write("second")
    app, bot, api = await world(api=api)
    await bot.poll()
    await bot.poll()
    await finish(app, bot)
    assert [m["content"] for m in app.db.all("SELECT content FROM messages WHERE role='user' ORDER BY id")] == ["first", "second"]
    assert len(api.sent()) == 2


async def test_a_crash_before_it_is_stored_brings_the_message_again(world, monkeypatch):
    app, bot, api = await world()
    api.write("important")

    def crash(*args, **kw):
        real(*args, **kw)
        raise KeyboardInterrupt  # ends the program, unlike an ordinary error

    real = app.db.set_setting
    monkeypatch.setattr(app.db, "set_setting", crash)
    with pytest.raises(KeyboardInterrupt):
        await bot.poll()
    monkeypatch.undo()
    assert not app.db.scalar("SELECT COUNT(*) FROM messages")  # both or neither
    await bot.poll()
    await bot.poll()
    assert app.db.scalar("SELECT COUNT(*) FROM messages WHERE role='user'") == 1


async def test_a_message_that_cannot_be_handled_does_not_block_the_next(world, monkeypatch):
    app, bot, api = await world()
    real = app.receive
    monkeypatch.setattr(app, "receive", lambda conv, text, *a: 1 / 0 if text == "bad" else real(conv, text, *a))
    api.write("bad")
    api.write("good")
    await bot.poll()
    await finish(app, bot)
    assert "could not handle" in api.texts()[0] and api.texts()[1] == "pong"


# Trouble with the connection
async def test_two_pollers_a_webhook_and_a_bad_token_are_explained(world):
    app, bot, api = await world()
    run = asyncio.create_task(bot.run())
    await until(bot.connected)
    assert bot.state == "connected as @castellan_test_bot" and api.sent("setMyCommands")[0]["scope"] == {"type": "chat", "chat_id": ME}
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)
    bot.api = Api(TOKEN, httpx.MockTransport(api))
    for answer, words in (((409, "Conflict: terminated by other getUpdates request; make sure that only one bot instance is running"), "another program is using this bot"),
                          ((409, "Conflict: can't use getUpdates method while webhook is active"), "webhook"),
                          ((401, "Unauthorized"), "rejected"), ((429, "Too Many Requests: retry after 9", {"retry_after": 9}), "asked to wait")):
        with pytest.raises(TelegramError) as caught:
            api.fail["getUpdates"] = [answer]
            await bot.poll()
        wait = bot._trouble(caught.value)
        assert words in bot.state and wait >= 9


async def test_it_reconnects_by_itself(world):
    app, bot, api = await world()
    api.fail["getUpdates"] = [httpx.ConnectError("no route")]
    run = asyncio.create_task(bot.run())
    await until(lambda: "disconnected" in bot.state)
    assert not bot.connected()
    await until(bot.connected)
    run.cancel()


async def test_429_waits_and_repeats_nothing(world):
    app, bot, api = await world()
    long = "\n".join(f"line {n} " + "x" * 60 for n in range(150))
    app.notifier.queue("", {"text": long, "title": "", "task_id": "", "kind": "chat", "state": ""}, channel="telegram")
    app.notifier.queue("", {"text": "after", "title": "", "task_id": "", "kind": "chat", "state": ""}, channel="telegram")
    api.fail["sendMessage"] = [None, (429, "Too Many Requests", {"retry_after": 30})]
    await bot.flush()
    await bot.flush()
    assert len(api.sent()) == 1 and app.db.scalar("SELECT COUNT(*) FROM outbox WHERE status='pending' AND attempts=0") == 2
    assert 28 < bot.hold_until - time.time() <= 30
    bot.hold_until = bot._quiet_until = 0
    await bot.flush()
    joined = "\n".join(api.texts())
    assert all(joined.count(f"line {n} ") == 1 for n in range(150)) and api.texts()[-1] == "after"


async def test_a_blocked_bot_keeps_messages_and_a_day_later_uses_discord(world):
    app, bot, api = await world()
    bot._online = True
    other = app.surfaces.add(Fake(app, "discord", ("channels",)))
    app.configure({"notifications.direct_messages": ["telegram"]}, "test")
    app.notify("the disk is full", severity="high", event="discovery")
    api.fail["sendMessage"] = [(403, "Forbidden: bot was blocked by the user")]
    await bot.flush()
    assert not bot.connected() and app.db.scalar("SELECT COUNT(*) FROM outbox WHERE status='pending'") == 1
    app.db.execute("UPDATE outbox SET created=created-90000")
    app.notifier.settle()
    await other.flush()
    assert other.got == [("", "the disk is full")]


# The token
async def test_the_token_never_leaves_the_program(world, caplog, tmp_path):
    app, bot, api = await world()
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore"):
        monkey = logging.getLogger(name)
        monkey.setLevel(logging.DEBUG)
    api.fail = {"getUpdates": [httpx.ConnectError(f"https://api.telegram.org/bot{TOKEN}/getUpdates")], "sendMessage": [(400, f"bad {TOKEN}"), (400, f"bad {TOKEN}")]}
    try:
        with pytest.raises(TelegramError) as caught:
            await bot.poll()
        assert TOKEN not in str(caught.value) and caught.value.__suppress_context__
        app.notify("hello", event="discovery", severity="high")
        await bot.flush()
        await bot.poll()
        logging.getLogger("castellan.test").error("a mistake with https://api.telegram.org/bot%s/x", TOKEN)
        try:
            raise ValueError(f"/bot{TOKEN}/getMe")
        except ValueError:
            logging.getLogger("castellan.test").exception("oops")
    finally:
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
    assert any(TOKEN in r.getMessage() for r in caplog.records)  # httpx does write it, so the next lines prove something
    for form in (log.JsonFormatter(), log.ConsoleFormatter()):
        assert not any(TOKEN in form.format(r) for r in caplog.records)
    row = app.db.one("SELECT * FROM outbox")
    assert row["error"] and "123456789:" not in json.dumps(app.db.all("SELECT * FROM outbox")) + json.dumps(app.db.all("SELECT * FROM audit"))
    monkeyed = log._known.copy()
    log._known.discard(TOKEN)
    try:
        assert TOKEN not in log.redact(f"/bot{TOKEN}/getMe") and "AAFake" not in log.redact(f"bot{TOKEN.replace(':', '%3A')}/getMe")  # by its form alone
    finally:
        log._known.update(monkeyed)


# Formatting
def test_formatting_becomes_telegrams_html():
    out = to_html("## Title\n**bold** *it* _it_ ~~no~~ `a<b` <t:1700000000:R> <#123> [doc](https://x.org/a_b_c?q=1&r=2)\n-# small\n- one\n> said\n```py\nif a < b: **x**\n```", "UTC",
                  lambda ident: "general & co")
    assert "<b>Title</b>\n<b>bold</b> <i>it</i> <i>it</i> <s>no</s> <code>a&lt;b</code>" in out
    assert '<tg-time unix="1700000000" format="r">2023-11-14 22:13</tg-time> general &amp; co <a href="https://x.org/a_b_c?q=1&amp;r=2">doc</a>' in out
    assert "<i>small</i>\n• one\n<blockquote>said</blockquote>\n" in out and '<pre><code class="language-py">if a &lt; b: **x**</code></pre>' in out


@pytest.mark.parametrize("text,expected", [
    ("1 < 2 & 3 > 2", "1 &lt; 2 &amp; 3 &gt; 2"), ("snake_case_name and 2*3*4", "snake_case_name and 2*3*4"), ("[x](javascript:alert)", "[x](javascript:alert)"),
    ("https://x.org/_a_/b*c*", "https://x.org/_a_/b*c*"), ("```\nopen", "<pre>open</pre>"), ("<script>alert(1)</script>", "&lt;script&gt;alert(1)&lt;/script&gt;"),
    ("| a | b |\n|---|---|\n| 1 | 2 |", "<pre>| a | b |\n|---|---|\n| 1 | 2 |</pre>"), ("\x000\x00", "0"), ("**a `b` c**", "<b>a <code>b</code> c</b>")])
def test_formatting_details(text, expected):
    assert to_html(text) == expected


def test_plain_text_has_no_discord_codes():
    assert plain("-# Updated <t:1700000000:t> in <#5>", "UTC") == "Updated 22:13 in a Discord channel"


async def test_refused_formatting_is_sent_as_plain_text(world):
    app, bot, api = await world()
    app.notify("a **b", title="T", event="discovery")
    api.fail["sendMessage"] = [(400, "Bad Request: can't parse entities: unsupported start tag")]
    await bot.flush()
    sent = api.sent()[0]
    assert "parse_mode" not in sent and "a **b" in sent["text"] and app.db.scalar("SELECT status FROM outbox") == "sent"


def test_long_messages_keep_their_code_blocks():
    text = "intro\n```python\n" + "\n".join(f"print({n})" for n in range(900)) + "\n```\nend"
    pieces = parts(text)
    assert len(pieces) > 2 and all(p.count("```") % 2 == 0 for p in pieces) and all(size(p) <= 4096 for p in pieces)
    joined = "".join(pieces)
    assert all(f"print({n})\n" in joined for n in range(900)) and all("<pre>" in to_html(p) or "language-python" in to_html(p) for p in pieces)
    assert all(size(p) <= 4096 for p in parts("🙂" * 9000)) and "".join(parts("🙂" * 9000)).count("🙂") == 9000


# Live answers
async def test_an_answer_is_shown_while_it_is_written(world):
    app, bot, api = await world()
    bot._online = True
    api.write("tell me")
    await bot.poll()
    task = app.db.one("SELECT id FROM tasks")["id"]
    await wait_state(app, task, "completed")
    await bot.show_streams()
    assert api.sent("sendChatAction") == [{"chat_id": ME, "action": "typing"}]
    bot.hear({"type": "chat.delta", "task_id": task, "text": "Once **upon"})
    await bot.show_streams()
    bot.hear({"type": "chat.delta", "task_id": task, "text": " a time"})
    await bot.show_streams()  # too soon for another
    draft = api.sent("sendMessageDraft")
    assert len(draft) == 1 and draft[0]["draft_id"] and "Once **upon" in draft[0]["text"]
    bot._streams[task]["edited"] = 0
    api.fail["sendMessageDraft"] = [(400, "x"), (400, "x")]
    await bot.show_streams()
    assert bot._streams[task]["drafts"] is False
    await bot.flush()
    assert task not in bot._streams and api.texts() == ["pong"]


# Files
async def test_files_and_pictures_come_in(world):
    seen = []
    app, bot, api = await world(lambda req: seen.append(req) or "pong")
    api.files = {"big": b"\xff\xd8photo", "doc": b"numbers", "p2": b"\xff\xd8two"}
    api.write(photo=[{"file_id": "small", "file_size": 1}, {"file_id": "big", "file_size": 9}], caption="look", media_group_id="g")
    api.write(photo=[{"file_id": "p2", "file_size": 9}], media_group_id="g")
    api.write(document={"file_id": "doc", "file_name": "../../a.csv", "mime_type": "text/csv", "file_size": 7})
    api.write(document={"file_id": "huge", "file_name": "huge.iso", "file_size": 21_000_000}, caption="this one")
    await bot.poll()
    rows = app.db.all("SELECT content, attachments FROM messages WHERE role='user' ORDER BY id")
    assert [r["content"] for r in rows][:2] == ["look", "(see the attached files)"] and "huge.iso was skipped" in rows[2]["content"]
    assert [len(json.loads(r["attachments"])) for r in rows] == [2, 1, 0]
    saved = json.loads(rows[1]["attachments"])[0]["path"]
    assert open(saved, "rb").read() == b"numbers" and str(app.cfg.dir("artifacts")) in saved and ".." not in saved


async def test_voice_and_stickers_are_answered_politely(world):
    app, bot, api = await world()
    api.write(voice={"file_id": "v", "duration": 3})
    api.write(sticker={"file_id": "s"})
    await bot.poll()
    await bot.flush()
    assert "not supported yet" in api.texts()[0] and "not this kind" in api.texts()[1] and not app.db.scalar("SELECT COUNT(*) FROM tasks")


async def test_files_go_out(world, tmp_path, monkeypatch):
    from castellan import telegram_bot

    app, bot, api = await world()
    api.write("hi")
    await bot.poll()
    await finish(app, bot)
    task = app.orchestrator.get(app.db.scalar("SELECT id FROM tasks"))
    for name, caption in (("a.png", "a picture"), ("b.txt", "c" * 1500), ("odd.png", "")):
        (tmp_path / name).write_bytes(b"data")
        app.send_file(tmp_path / name, caption, task)
    await bot.flush()
    api.fail["sendPhoto"] = [(400, "PHOTO_INVALID_DIMENSIONS")]
    app.send_file(tmp_path / "odd.png", "", task)
    await bot.flush()
    assert [v["file"] for v in api.sent("sendPhoto")] == [("photo", "a.png"), ("photo", "odd.png")] and api.sent("sendPhoto")[0]["caption"] == "a picture"
    assert [v["file"][1] for v in api.sent("sendDocument")] == ["b.txt", "odd.png"] and "c" * 1500 in api.texts()
    monkeypatch.setattr(telegram_bot, "MAX_UPLOAD", 3)
    app.send_file(tmp_path / "b.txt", "", task)
    await bot.flush()
    assert "too large for Telegram" in api.texts()[-1]


# Commands and questions
async def test_commands(world):
    app, bot, api = await world()
    for text in ("/start", "/help@castellan_test_bot", "/status", "/tasks", "/queue", "/model", "/model claude/haiku", "/new", "/login", "/nonsense", "/task", "/task t00000000"):
        api.write(text)
    await bot.poll()
    await bot.flush()
    texts = api.texts()
    assert len(texts) == 12 and "Talk to me" in texts[0] and "Talk to me" in texts[1] and "Castellan" in texts[2] and "claude/haiku" in texts[6] and "fresh start" in texts[7]
    assert "dashboard" in texts[8] and "There is no" in texts[9] and "no task" in texts[11]
    assert not app.db.scalar("SELECT COUNT(*) FROM tasks") and "<t:" not in "".join(texts)


async def test_background_work_reports_here_and_its_question_is_answered_by_a_reply(world):
    app, bot, api = await world()
    api.write("/task Count the ships")
    await bot.poll()
    task = app.db.scalar("SELECT id FROM tasks WHERE kind='task'")
    await finish(app, bot, "task")
    assert any("Task completed" in t for t in api.texts())
    app.db.update("tasks", {"id": task}, state="waiting", wait_reason="question", question="Which port?", finished=None)
    app.ask(app.orchestrator.get(task), "Which port?")
    await bot.flush()
    row = app.db.one("SELECT sent_id FROM outbox WHERE payload LIKE '%Which port?%' AND sent_id<>''")
    api.write("The big one", reply_to_message={"message_id": int(row["sent_id"].split(":")[1])})
    before = app.db.scalar("SELECT COUNT(*) FROM tasks WHERE kind='chat'")
    await bot.poll()
    assert app.orchestrator.get(task)["state"] != "waiting" and app.db.scalar("SELECT COUNT(*) FROM tasks WHERE kind='chat'") == before


# Approvals on two platforms
class Discordish(Fake):
    def __init__(self, app):
        super().__init__(app, "discord", ("channels", "threads"))
        self.outcomes = []

    async def send(self, target, payload):
        await super().send(target, payload)
        return "500:1"

    async def show_outcome(self, row, outcome):
        self.outcomes.append(outcome)


async def test_a_request_is_decided_once_and_shown_as_decided_everywhere(world):
    app, bot, api = await world()
    other = app.surfaces.add(Discordish(app))
    app.configure({"notifications.direct_messages": ["discord", "telegram"]}, "test")
    ran = []
    app.approvals.on("protected_setting", lambda p, actor: ran.append(actor) or "It is changed.")
    first, second, third = (app.approvals.request("protected_setting", f"Change {n}", "Details", {"n": n}, "agent") for n in "abc")
    for surface in (bot, other):
        await surface.flush()
        await surface.show_decisions()
    markup = api.sent()[0]["reply_markup"]["inline_keyboard"][0]
    assert [b["text"] for b in markup] == ["Approve", "Decline"] and all(len(b["callback_data"].encode()) <= 64 for b in markup) and not other.outcomes
    api.press(f"approval:{first['id']}:yes", user=STRANGER)
    await bot.poll()
    assert app.approvals.get(first["id"])["state"] == "pending" and not api.sent("answerCallbackQuery")
    api.press(f"approval:{first['id']}:yes")
    api.press(f"approval:{first['id']}:no")
    await bot.poll()
    await other.show_decisions()
    assert ran == [f"telegram:{ME}"] and app.approvals.get(first["id"])["state"] == "approved" and other.outcomes == ["It is changed."]
    assert [a["text"] for a in api.sent("answerCallbackQuery")] == ["It is changed.", "Already approved."]
    edit = api.sent("editMessageText")[0]
    assert "Outcome" in edit["text"] and "It is changed." in edit["text"] and "reply_markup" not in edit
    await app.approvals.decide(second["id"], False, WHO, "discord:1")  # on the other platform
    app.db.execute("UPDATE approvals SET created=0 WHERE id=?", (third["id"],))
    app.approvals.expire()
    for surface in (bot, other):
        await surface.show_decisions()
        await surface.show_decisions()
    assert len(api.sent("editMessageText")) == 3 and "Declined" in api.sent("editMessageText")[1]["text"] and "Expired" in api.sent("editMessageText")[2]["text"]
    assert len(other.outcomes) == 3 and len(ran) == 1


async def test_a_slow_decision_does_not_hold_up_the_chat(world, monkeypatch):
    app, bot, api = await world()
    gate = asyncio.Event()

    async def slow(payload, actor):
        await gate.wait()
        return "Finished."

    app.approvals.on("protected_setting", slow)
    request = app.approvals.request("protected_setting", "Slow", "Details", {}, "agent")
    app.configure({"notifications.direct_messages": ["telegram"]}, "test")
    await bot.flush()
    api.press(f"approval:{request['id']}:yes")
    await bot.poll()
    assert api.sent("answerCallbackQuery")[0]["text"] == "I am on it." and not api.sent("editMessageText")
    gate.set()
    await until(lambda: app.approvals.get(request["id"])["outcome"])
    await bot.show_decisions()
    assert "Finished." in api.sent("editMessageText")[0]["text"]


async def test_a_sign_in_request_says_where_to_do_it(world):
    app, bot, api = await world()
    app.notify("Claude needs you", title="Sign in again", event="provider", severity="high", buttons=[{"label": "Sign in", "id": "signin:claude:start", "style": "primary"}])
    await bot.flush()
    assert "dashboard" in api.texts()[0] and not api.sent()[0].get("reply_markup")


async def test_doctor_looks_without_fetching_messages(world):
    app, bot, api = await world(paired=False)
    out = []
    await doctor._telegram(app.cfg, lambda *a: out.append(a), httpx.MockTransport(api))
    assert [s for _, s, _ in out] == ["ok", "warn", "warn"] and "setjoingroups" in out[2][2] and not api.sent("getUpdates")
    api.fail["getMe"] = [(401, "Unauthorized")]
    out.clear()
    await doctor._telegram(app.cfg, lambda *a: out.append(a), httpx.MockTransport(api))
    assert out[0][1] == "fail" and "rejected" in out[0][2]

"""Telegram connection: long polling, the owner's private chat, answers while they are written, approvals and files.

Only one person is served, recognised by the numeric user ID in `access.telegram_id`, in the private chat with the bot. Everyone else
and every group gets no answer. The position in Telegram's queue is stored in the same transaction as the message it belongs to.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from pathlib import Path

from . import log, pairing
from .access import OWNER, Principal
from .commands import Commands
from .surface import Gone, Later, Surface
from .telegram_api import MAX_DOWNLOAD, MAX_PHOTO, MAX_UPLOAD, Api, TelegramError
from .telegram_text import LIMIT, parts, plain, size, to_html

logger = log.get("telegram")
COMMANDS = {"help": "What I can do here", "new": "Start over with an empty history", "status": "How I am doing", "tasks": "Your tasks", "queue": "What is waiting",
            "model": "Show or change the model of this chat", "task": "Start a task, or show or answer one"}
HELP = """**Talk to me** by writing here. Send pictures and files with your question. Long work runs in the background and reports here.

`/new` start over; the record and my memory stay
`/task <what to do>` start work in the background
`/task <id>` show a task · `/task <id> <answer>` answer its question, or simply reply to the question
`/tasks` · `/queue` · `/status`
`/model` show the model · `/model <name>` change it for this chat

Channels, projects, sign-ins and settings: on Discord, in the dashboard or in the terminal."""
SIGN_IN = "Sign in under **Models** in the dashboard, with `/login` on Discord, or in the terminal of the machine. That is not possible in Telegram."
KINDS = ("photo", "document", "audio", "video", "animation")
PICTURES = (".png", ".jpg", ".jpeg", ".webp")


class TelegramBot(Surface):
    name, label = "telegram", "Telegram"

    def __init__(self, app, transport=None, poll: float = 50):
        self.app, self.cfg, self.db = app, app.cfg, app.db
        self.commands = Commands(app)
        self.api: Api | None = None
        self._transport, self._poll = transport, poll
        self._online = self._closing = False
        self._bot = 0  # the bot's own ID; another bot has another queue
        self._streams: dict[str, dict] = {}  # chat task id -> what is being written
        self._quiet_until = 0.0  # Telegram asked us to wait
        self._blocked_until = 0.0
        self._refused: dict[tuple, float] = {}
        self._sending = asyncio.Lock()  # a draft must not arrive after the answer it belongs to
        self._jobs: set[asyncio.Task] = set()

    @property
    def owner(self) -> int:
        return int(self.cfg.get("access.telegram_id") or 0)

    def connected(self) -> bool:
        return self._online and self.configured() and time.time() >= self._blocked_until

    async def close(self) -> None:
        self._closing = True
        for job in self._jobs:
            job.cancel()

    # Connection
    async def run(self) -> None:
        workers = [asyncio.create_task(self.deliver_loop()), asyncio.create_task(self._stream_loop())]
        try:
            while not self._closing:
                token = self.cfg.secrets.get("TELEGRAM_TOKEN")
                if not token or not self.cfg.get("telegram.enabled"):
                    self.state = "needs a bot token" if self.cfg.get("telegram.enabled") else "disabled"
                    await asyncio.sleep(2)
                    continue
                self.state, self.api = "connecting", Api(token, self._transport)
                try:
                    await self._serve(token)
                finally:
                    self._online = False
                    await self.api.close()
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    def _current(self, token: str) -> bool:
        return not self._closing and self.cfg.secrets.get("TELEGRAM_TOKEN") == token and self.cfg.get("telegram.enabled")

    async def _serve(self, token: str) -> None:
        """Poll until the token or the setting changes."""
        delay, named, listed = 2.0, "", 0
        while self._current(token):
            try:
                if not named:
                    me = await self.api.call("getMe")
                    self._bot, named = me["id"], me.get("username", "")
                    self.db.set_setting("telegram.bot", {"id": me["id"], "username": named})
                if self.owner and listed != self.owner:
                    await self._list_commands()
                    listed = self.owner
                await self.poll()
                delay = 2.0
                if time.time() >= self._blocked_until:
                    self.state = f"connected as @{named}" if self.owner else f"@{named} waits to be paired: castellan telegram-pair"
            except TelegramError as exc:
                self._online = False
                wait = self._trouble(exc) or delay
                delay = min(delay * 2, 60)
                until = time.time() + wait
                while time.time() < until and self._current(token):
                    await asyncio.sleep(min(1, wait))

    def _trouble(self, exc: TelegramError) -> float:
        """Say what is wrong, and how long to wait. 0 means a little longer each time."""
        before, wait = self.state, 0.0
        if exc.code in (401, 404):
            self.state, wait = "the bot token was rejected", 300
        elif exc.code == 409 and "webhook" in exc.text.lower():
            self.state, wait = "this bot has a webhook, so another service uses it. Use a bot of its own for Castellan", 60
        elif exc.code == 409:
            self.state, wait = "another program is using this bot, perhaps a second Castellan. Stop it, or use a bot of its own", 30
        elif exc.code == 429:
            self.state, wait = "Telegram asked to wait", max(exc.retry_after, 1)
        else:
            self.state = f"disconnected: {exc}"
        if self.state != before:
            log.event(logger, self.state)
        return wait

    async def _list_commands(self) -> None:
        """Only the owner sees them."""
        try:
            await self.api.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS.items()], scope={"type": "chat", "chat_id": self.owner})
        except TelegramError as exc:
            if exc.code in (0, 401, 409, 429):
                raise
            logger.info("the commands were not listed: %s", exc)  # the owner has not opened the chat yet

    # Incoming
    @property
    def _place(self) -> str:
        return f"telegram.offset.{self._bot}"

    async def poll(self) -> int:
        """One round: fetch, handle and remember. Telegram forgets an update once a later offset is asked for, which happens after it is stored."""
        after = self.db.setting(self._place)
        ask = {"offset": after + 1 if after is not None else None, "allowed_updates": ["message", "callback_query"]}
        updates = await self.api.call("getUpdates", wait=self._poll + 20, timeout=int(self._poll), **ask)
        self._online = True
        if updates and (updates[-1].get("message") or {}).get("media_group_id"):
            await asyncio.sleep(min(1, self._poll))  # pictures sent together arrive one by one; the same offset brings all of them again
            updates = await self.api.call("getUpdates", timeout=0, **ask)
        groups: list[list[dict]] = []
        for update in updates:
            album = (update.get("message") or {}).get("media_group_id")
            if album and groups and (groups[-1][0].get("message") or {}).get("media_group_id") == album:
                groups[-1].append(update)
            else:
                groups.append([update])
        for group in groups:
            await self._handle(group)
        return len(updates)

    def _done(self, group: list[dict]) -> None:
        self.db.set_setting(self._place, max(u["update_id"] for u in group))

    async def _handle(self, group: list[dict]) -> None:
        try:
            if query := group[0].get("callback_query"):
                await self._pressed(query)
            elif group[0].get("message"):
                await self._message([u["message"] for u in group], group)
        except TelegramError:
            raise  # not stored, so it comes again
        except Exception:
            logger.exception("a Telegram message could not be handled")
            if (group[0].get("message") or {}).get("from", {}).get("id") == self.owner:
                self._say("⚠️ I could not handle your last message. The log says why.")
        self._done(group)

    def _who(self, sender: dict, chat: dict, where: str) -> Principal | None:
        who = self.app.access.telegram(sender.get("id", 0), chat.get("type", ""), chat.get("id", 0))
        if who is None:
            self.refuse(sender.get("id", 0), where if chat.get("type") == "private" else "group")
        return who

    async def _message(self, messages: list[dict], group: list[dict]) -> None:
        first = messages[0]
        sender, chat, text = first.get("from") or {}, first["chat"], first.get("text") or ""
        if chat.get("type") == "private" and sender.get("id") and not sender.get("is_bot") and (right := pairing.attempt(self.db, text)) is not None:
            if right:
                self._pair(sender, group)
            else:
                self.db.audit(f"telegram:{sender['id']}", "unauthorized", "wrong pairing code")
            return
        if self._who(sender, chat, "direct message") is None:
            return
        if self._blocked_until:
            self._blocked_until = self.hold_until = 0.0
        actor, conv = f"telegram:{sender['id']}", self.app.conversation("telegram", str(chat["id"]), "Telegram")
        if text.startswith("/"):
            answer = await self._command(text, conv, actor)
            with self.db.tx():
                self._say(answer)
                self._done(group)
            return
        if (asked := self._question(first)) and text:
            with self.db.tx():
                self._say(self.commands.answer(OWNER, asked, text, actor))
                self._done(group)
            return
        text = next((t for m in messages if (t := m.get("text") or m.get("caption"))), "")
        files, notes = [], []
        for message in messages:
            await self._attached(message, files, notes)
        if not text and not files:
            with self.db.tx():
                self._say("\n".join(notes) or "I can read text, pictures and files here, but not this kind of message.")
                self._done(group)
            return
        with self.db.tx():
            task = self.app.receive(conv, "\n".join([text, *(f"({n})" for n in notes)]).strip(), files, OWNER, f"tg:{chat['id']}:{first['message_id']}")
            self._done(group)
        self._streams[task["id"]] = {"id": first["message_id"], "text": "", "shown": "", "edited": 0.0, "typed": 0.0, "drafts": True}

    async def _attached(self, message: dict, files: list[dict], notes: list[str]) -> None:
        if message.get("voice") or message.get("video_note"):
            notes.append("Voice messages are not supported yet. Please write.")
            return
        kind = next((k for k in KINDS if message.get(k)), "")
        if not kind:
            return
        item = message[kind][-1] if kind == "photo" else message[kind]  # the last size of a picture is the largest
        name = item.get("file_name") or f"{kind}-{message['message_id']}{'.jpg' if kind == 'photo' else '.mp4' if kind in ('video', 'animation') else ''}"
        if item.get("file_size", 0) > MAX_DOWNLOAD:
            notes.append(f"The file {name} was skipped. Telegram gives bots files of up to 20 MB; upload it in the dashboard.")
            return
        try:
            data = await self.api.download(item["file_id"])
            files.append(self.app.store_upload(name, data, "image/jpeg" if kind == "photo" else item.get("mime_type"), OWNER))
        except (TelegramError, OSError) as exc:
            notes.append(f"The file {name} could not be read: {exc}")

    def _pair(self, sender: dict, group: list[dict]) -> None:
        name = " ".join(p for p in (sender.get("first_name"), sender.get("last_name")) if p) or "you"
        self.cfg.configure({"access.telegram_id": sender["id"]}, "pairing")
        with self.db.tx():
            pairing.finish(self.db, sender["id"], name)
            self.db.audit(f"telegram:{sender['id']}", "paired", "this Telegram account is now the owner's")
            self._done(group)
        log.event(logger, "paired", user=sender["id"])
        self.app.bus.publish("settings")
        self._say(f"Paired. I am {self.cfg.get('agent.name')}, and I answer only you here. Write to me, or send /help.")
        others = [s for s in self.app.surfaces if s is not self and s.configured()]
        if others:
            self.app.notifier.queue("", {"text": f"The Telegram account {name} ({sender['id']}) can now give me orders. If that was not you, run `castellan telegram-pair --remove`.",
                                         "title": "Telegram is paired", "task_id": "", "kind": "notice", "state": "", "severity": "high"}, channel=others[0].name)

    def _question(self, message: dict) -> str:
        """The task whose question this message replies to."""
        ident = (message.get("reply_to_message") or {}).get("message_id")
        row = self.db.one("SELECT payload FROM outbox WHERE channel=? AND sent_id=?", (self.name, f"{message['chat']['id']}:{ident}")) if ident else None
        task = self.db.one("SELECT id FROM tasks WHERE id=? AND state='waiting' AND wait_reason='question'", (json.loads(row["payload"])["task_id"],)) if row else None
        return task["id"] if task else ""

    async def _command(self, text: str, conv: dict, actor: str) -> str:
        head, _, rest = text.partition(" ")
        name, rest = head[1:].partition("@")[0].lower(), rest.strip()
        self.db.audit(actor, "command", name[:40])
        run = self.commands
        try:
            if name in ("help", "start"):
                return HELP
            if name == "new":
                self.app.reset_conversation(conv)
                return "This is a fresh start. The record and my long-term memory stay."
            if name == "status":
                return await run.status(OWNER)
            if name == "tasks":
                return run.tasks(OWNER, rest)
            if name == "queue":
                return run.queue(OWNER)
            if name == "model":
                return run.model(OWNER, conv, rest, actor)
            if name == "task" and rest:
                ident, _, answer = rest.partition(" ")
                ident = ident.strip("`")
                if self.db.one("SELECT 1 FROM tasks WHERE id=?", (ident,)):
                    return run.answer(OWNER, ident, answer.strip(), actor) if answer.strip() else run.task(OWNER, ident)
                if re.fullmatch(r"t[0-9a-f]{8}", ident):
                    raise ValueError(f"no task {ident}")
                task = await self.app.start_task(OWNER, rest, conv)
                return f"Started `{task['id']}`. I report here."
            if name in ("login", "provider-login"):
                return SIGN_IN
        except (ValueError, KeyError) as exc:
            return f"⚠️ {exc}"
        return "Write `/task` followed by what to do, or by the id of a task." if name == "task" else f"There is no `/{name[:40]}` here. /help shows what there is."

    # Approvals
    async def _pressed(self, query: dict) -> None:
        chat = (query.get("message") or {}).get("chat") or {"type": "private", "id": query["from"]["id"]}
        if self._who(query["from"], chat, "button") is None:
            return
        match = re.fullmatch(r"approval:(\w+):(yes|no)", query.get("data") or "")
        if not match:
            await self._answer(query, "This button is no longer used.")
            return

        async def decide() -> str:
            try:
                return await self.app.approvals.decide(match[1], match[2] == "yes", OWNER, f"telegram:{query['from']['id']}")
            except ValueError as exc:
                return str(exc)

        # Stored as decided at once. Carrying it out can take minutes, for example an update, and must not hold up the chat.
        job = asyncio.create_task(decide())
        self._jobs.add(job)
        job.add_done_callback(self._jobs.discard)
        done, _ = await asyncio.wait({job}, timeout=2)
        await self._answer(query, job.result() if done else "I am on it.")
        await self.show_decisions()

    async def _answer(self, query: dict, text: str) -> None:
        with contextlib.suppress(TelegramError):  # it only ends the button's waiting animation, and may be too late
            await self.api.call("answerCallbackQuery", callback_query_id=query["id"], text=text[:200])

    async def show_outcome(self, row: dict, outcome: str) -> None:
        payload, (chat, ident) = json.loads(row["payload"]), row["sent_id"].split(":")
        last, added = self._pieces(payload)[-1], f"\n\n**Outcome:** {outcome}"
        text = last + added if size(last + added) <= 3900 else (payload["title"].replace("*", "") + added)
        try:
            await self._formatted("editMessageText", text, chat_id=int(chat), message_id=int(ident))
        except TelegramError as exc:
            if exc.code != 400:
                raise
            if "not modified" not in exc.text:
                logger.info("a decided request could not be marked: %s", exc)

    # Outgoing
    def _say(self, text: str) -> None:
        """Through the outbox, so it arrives after a disconnect too."""
        self.app.notifier.queue(str(self.owner), {"text": text, "title": "", "task_id": "", "kind": "chat", "state": ""}, channel=self.name)

    def _channel(self, ident: str) -> str:
        row = self.db.one("SELECT title, kind FROM conversations WHERE channel='discord' AND (external_id=? OR external_id LIKE ?)", (ident, f"{ident}:%"))
        return f"\"{row['title']}\" on Discord" if row and row["title"] else ""

    async def _formatted(self, method: str, text: str, **values) -> dict:
        """With formatting, or as plain text when Telegram does not accept it."""
        zone = self.cfg.get("scheduler.timezone")
        preview = {} if method == "sendMessageDraft" else {"link_preview_options": {"is_disabled": True}}
        try:
            return await self.api.call(method, text=to_html(text, zone, self._channel), parse_mode="HTML", **preview, **values)
        except TelegramError as exc:
            if exc.code != 400 or "not modified" in exc.text:
                raise
            logger.info("sent without formatting: %s", exc)
        return await self.api.call(method, text=plain(text, zone, self._channel)[:LIMIT], **preview, **values)

    def _pieces(self, payload: dict) -> list[str]:
        text = payload["text"]
        if payload["kind"] == "chat":
            return parts(text + (f"\n-# {payload['note']}" if payload.get("note") else ""))
        title = payload["title"].replace("*", "").replace("\n", " ")[:250]
        foot = " · ".join(p for p in (payload["task_id"], payload["state"]) if p)
        if any(b.get("id", "").startswith("signin:") for b in payload.get("buttons") or []):
            text += f"\n\n{SIGN_IN}"
        return parts((f"**{title}**\n" if title else "") + text + (f"\n-# {foot}" if foot else ""))

    @staticmethod
    def _buttons(payload: dict) -> dict | None:
        row = [{"text": b["label"], **({"url": b["url"]} if b.get("url") else {"callback_data": b["id"], "style": b.get("style", "primary")})}
               for b in payload.get("buttons") or [] if b.get("url") or b["id"].startswith("approval:")]
        return {"inline_keyboard": [row]} if row else None

    async def send(self, target: str, payload: dict) -> str:
        chat = self.owner
        if target and target != str(chat):
            raise Gone("this is not the paired Telegram account")
        if time.time() < self._quiet_until:
            raise Later(self._quiet_until - time.time())
        self._streams.pop(payload["task_id"], None)
        try:
            async with self._sending:
                return f"{chat}:{await self._send(chat, payload)}"
        except TelegramError as exc:
            if exc.code == 403:  # stopped by the owner. Important messages take another way after a day; a message from the owner ends it.
                self._blocked_until, self.state = time.time() + 600, "you blocked the bot in Telegram"
                raise Later(600) from None
            if exc.code == 429:
                self._quiet_until = time.time() + max(exc.retry_after, 1)
                raise Later(max(exc.retry_after, 1)) from None
            if exc.code in (0, 401, 404, 409) or exc.code >= 500:
                raise Later(10) from None
            raise

    async def _send(self, chat: int, payload: dict) -> int:
        """Returns the ID of the last message. `done` counts what already arrived, so a pause in the middle repeats nothing."""
        if payload["kind"] == "file":
            return await self._file(chat, payload)
        pieces, ident = self._pieces(payload), 0
        for number, piece in enumerate(pieces):
            if number < payload.get("done", 0):
                continue
            markup = self._buttons(payload) if number == len(pieces) - 1 else None
            ident = (await self._formatted("sendMessage", piece, chat_id=chat, reply_markup=markup))["message_id"]
            payload["done"] = number + 1
        return ident

    async def _file(self, chat: int, payload: dict) -> int:
        path, text = Path(payload["file"]), payload["text"]
        problem = "no longer exists" if not path.is_file() else "is too large for Telegram. It is available in the dashboard" if path.stat().st_size > MAX_UPLOAD else ""
        if problem:
            return (await self._formatted("sendMessage", f"{text}\n`{path.name}` {problem}.".strip(), chat_id=chat))["message_id"]
        caption = plain(text) if size(text) <= 1000 else ""
        ident = 0
        if not payload.get("done"):
            ways = [("sendDocument", "document")]
            if path.suffix.lower() in PICTURES and path.stat().st_size <= MAX_PHOTO:
                ways.insert(0, ("sendPhoto", "photo"))
            for method, field in ways:
                try:
                    ident = (await self.api.call(method, files={field: path}, chat_id=chat, caption=caption or None))["message_id"]
                    break
                except TelegramError as exc:
                    if exc.code != 400 or method == "sendDocument":
                        raise  # a picture with unusual proportions still goes as a file
            payload["done"] = 1
        for number, piece in enumerate(parts(text) if text and not caption else [], 1):
            if number >= payload["done"]:
                ident = (await self._formatted("sendMessage", piece, chat_id=chat))["message_id"]
                payload["done"] = number + 1
        return ident

    # Answers while they are written: a draft that Telegram shows for 30 seconds and that the finished message replaces
    async def _stream_loop(self) -> None:
        with self.app.bus.subscribe() as queue:
            while True:
                with contextlib.suppress(asyncio.TimeoutError):
                    self.hear(await asyncio.wait_for(queue.get(), 0.5))
                    while not queue.empty():
                        self.hear(queue.get_nowait())
                try:
                    await self.show_streams()
                except Exception:
                    logger.exception("a draft was not shown")

    def hear(self, event: dict) -> None:
        stream = self._streams.get(event.get("task_id", ""))
        if not stream:
            return
        if event["type"] == "chat.delta":
            stream["text"] = event["text"] if stream.pop("fresh", False) else stream["text"] + event["text"]
        elif event["type"] == "chat.message":
            stream["fresh"] = True  # the next text starts a new message block
        elif event["type"] == "tool.start":
            stream["tool"] = event["tool"]
        elif event["type"] == "chat.done":
            del self._streams[event["task_id"]]

    async def show_streams(self) -> None:
        for task, stream in list(self._streams.items()):
            now = time.time()
            if not self.connected() or now < self._quiet_until:
                return
            text = log.redact(stream["text"])[-3500:]
            shown = text + (f"\n-# {stream['tool'].replace('_', ' ')}" if text and stream.get("tool") else "")
            try:
                if shown.strip() and stream["drafts"]:
                    if now - stream["edited"] < (self.cfg.get("telegram.stream_interval_s") if shown != stream["shown"] else 20):
                        continue
                    async with self._sending:
                        if task in self._streams:  # otherwise the answer is there already
                            stream["edited"], stream["shown"] = now, shown
                            await self._formatted("sendMessageDraft", shown, chat_id=self.owner, draft_id=stream["id"])
                elif now - stream["typed"] > 4:
                    stream["typed"] = now
                    await self.api.call("sendChatAction", chat_id=self.owner, action="typing")
            except TelegramError as exc:
                if exc.code == 429:
                    self._quiet_until = now + max(exc.retry_after, 1)
                elif exc.code:
                    stream["drafts"] = False  # the typing indicator is left, and the answer comes in one piece
                    logger.info("no drafts for this answer: %s", exc)


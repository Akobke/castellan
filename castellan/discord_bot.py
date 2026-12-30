"""Discord connection: incoming messages, streamed answers, status messages, the outbox and presence.

Who may talk to the agent is decided by `Access`, from the immutable user ID and the server ID, before anything is stored.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from pathlib import Path

import discord
from discord import app_commands

from . import discord_commands, log
from .access import Denied, Principal
from .commands import ICONS, Commands
from .discord_workspace import DiscordWorkspace
from .signin import CODE
from .surface import SurfaceError
from .thinking import Thinking

logger = log.get("discord")
LIMIT = 1900
MAX_UPLOAD = 9_500_000
COLORS = {"completed": 0x2E9E6B, "failed": 0xC8453B, "waiting": 0xC98A1B}
OPEN = ("pending", "planning", "running", "delegated", "waiting")


class Gone(Exception):
    """The place a message was meant for is not available."""


def split(text: str, limit: int = LIMIT) -> list[str]:
    """Split at line breaks and keep code fences balanced across messages."""
    chunks, fence = [], ""
    while text:
        room = limit - len(fence) - 5
        if len(text) <= room:
            piece, text = text, ""
        else:
            cut = text.rfind("\n", room // 2, room)
            cut = cut if cut > 0 else room
            piece, text = text[:cut], text[cut:].lstrip("\n")
        piece = fence + piece
        open_fence = ""
        for match in re.finditer(r"^```(\w*)", piece, re.M):
            open_fence = "" if open_fence else f"```{match[1]}\n"
        if open_fence:
            piece += "\n```"
        fence = open_fence if text else ""
        chunks.append(piece)
    return chunks or ["(empty)"]


class ApprovalButton(discord.ui.DynamicItem[discord.ui.Button], template=r"approval:(?P<id>\w+):(?P<answer>yes|no)"):
    """Works after a restart too, because everything it needs is in its ID."""

    def __init__(self, ident: str, answer: str, label: str = "Approve", style=discord.ButtonStyle.success):
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"approval:{ident}:{answer}"))
        self.ident, self.answer = ident, answer

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["id"], match["answer"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.castellan.decide(interaction, self.ident, self.answer == "yes")


class SignInButton(discord.ui.DynamicItem[discord.ui.Button], template=r"signin:(?P<provider>claude|chatgpt):(?P<step>start|code)"):
    def __init__(self, provider: str, step: str, label: str = "Sign in", style=discord.ButtonStyle.primary):
        super().__init__(discord.ui.Button(label=label, style=style, custom_id=f"signin:{provider}:{step}"))
        self.provider, self.step = provider, step

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["provider"], match["step"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.castellan.signin_button(interaction, self.provider, self.step)


class CodeForm(discord.ui.Modal, title="Finish signing in"):
    """A form instead of a message, so the code never appears in the chat."""

    code = discord.ui.TextInput(label="Code from the sign-in page", placeholder="Paste the whole code", max_length=2000)

    def __init__(self, bot, provider: str):
        super().__init__(timeout=900)
        self.bot, self.provider = bot, provider

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.bot.signin_code(interaction, self.provider, str(self.code))


def buttons_view(buttons: list[dict]) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    for b in buttons:
        if b.get("url"):
            view.add_item(discord.ui.Button(label=b["label"], url=b["url"]))
            continue
        kind, ident, answer = b["id"].split(":")
        view.add_item((SignInButton if kind == "signin" else ApprovalButton)(ident, answer, b["label"], getattr(discord.ButtonStyle, b["style"])))
    return view


class DiscordBot(DiscordWorkspace):
    def __init__(self, app):
        self.app, self.cfg, self.db = app, app.cfg, app.db
        self.commands = Commands(app)
        self.client: discord.Client | None = None
        self.state = "not started"
        self._streams: dict[str, dict] = {}  # chat task id -> live message
        self._refused: dict[tuple, float] = {}
        self.thinking = Thinking(self)
        self._closing = False

    async def run(self) -> None:
        """Stay connected. discord.py resumes dropped connections; this restarts the client when it gives up."""
        delay = 5
        while not self._closing:
            token = self.cfg.secrets.get("DISCORD_TOKEN")
            if not self.cfg.get("discord.enabled") or not token or not self.cfg.get("access.owner_id"):
                self.state = "disabled" if not self.cfg.get("discord.enabled") else "needs a bot token and access.owner_id"
                await asyncio.sleep(5)
                continue
            self.state = "connecting"
            self.client = self._build()
            workers = [asyncio.create_task(self._deliver_loop()), asyncio.create_task(self._stream_loop()), asyncio.create_task(self._status_loop()),
                       asyncio.create_task(self.thinking.loop())]
            began = time.time()
            try:
                await self.client.start(token)
            except discord.LoginFailure:
                self.state = "the bot token was rejected"
                log.event(logger, self.state)
                delay = 300
            except discord.PrivilegedIntentsRequired:
                self.state = "enable the Message Content intent for the bot in the Discord developer portal"
                log.event(logger, self.state)
                delay = 300
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.state = f"disconnected: {type(exc).__name__}"
                logger.warning("discord connection failed: %s", exc)
            finally:
                for worker in workers:
                    worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
                with contextlib.suppress(Exception):
                    await self.client.close()
            delay = 5 if time.time() - began > 300 else min(delay * 2, 300)
            if not self._closing:
                await asyncio.sleep(delay)

    async def close(self) -> None:
        self._closing = True
        if self.client:
            with contextlib.suppress(Exception):
                await self.client.close()

    def connected(self) -> bool:
        return bool(self.client and self.client.is_ready() and not self.client.is_closed())

    def _build(self) -> discord.Client:
        intents = discord.Intents(guilds=True, guild_messages=True, dm_messages=True, message_content=True)
        client = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        client.castellan = self
        client.add_dynamic_items(ApprovalButton, SignInButton)
        tree = app_commands.CommandTree(client)

        @client.event
        async def on_ready():
            self.state = f"connected as {client.user}"
            log.event(logger, "discord ready", user=str(client.user))
            guild = int(self.cfg.get("discord.guild_id") or 0)
            try:
                tree.clear_commands(guild=None)
                discord_commands.register(self, tree)
                await tree.sync()
                if guild:
                    target = discord.Object(guild)
                    tree.clear_commands(guild=target)
                    discord_commands.register(self, tree, target)
                    await tree.sync(guild=target)
            except discord.HTTPException as exc:
                logger.warning("slash command sync failed: %s", exc)
            if guild and not client.get_guild(guild):
                self.app.alert_once("discord.guild", "I am not a member of the server in discord.guild_id. Invite me with the link from `castellan discord-invite`.")
            await self._catch_up()
            await self.look_around()

        @client.event
        async def on_message(message: discord.Message):
            await self.on_message(message)

        @client.event
        async def on_guild_channel_delete(channel):
            self.place_deleted(str(channel.id))

        @client.event
        async def on_raw_thread_delete(payload):
            self.place_deleted(str(payload.thread_id))

        return client

    def place_deleted(self, channel_id: str) -> None:
        """Someone removed a channel or thread on Discord. Its records stay."""
        for row in self.db.all("SELECT id FROM conversations WHERE channel='discord' AND (external_id=? OR external_id LIKE ? OR parent_channel=?)",
                               (channel_id, f"{channel_id}:%", channel_id)):
            conv = self.app.conversations.get(row["id"])
            self.app.conversations.event(conv, "place_deleted")
            self.app.conversations.set_status(conv, "archived", "discord")

    async def look_around(self) -> None:
        """Who can see what in the server. Helpful, but never in the way of the connection."""
        if self.cfg.get("discord.guild_id"):
            for step in (self.let_accounts_in, self.check_company):
                try:
                    await step()
                except (SurfaceError, discord.HTTPException, OSError) as exc:
                    logger.info("could not check the server: %s", exc)

    # Incoming
    def refuse(self, user_id: int, where: str) -> None:
        """Record an unauthorized attempt, at most once an hour per person and place, without the content."""
        key = (user_id, where)
        if time.time() - self._refused.get(key, 0) > 3600:
            if len(self._refused) > 5000:
                self._refused.clear()
            self._refused[key] = time.time()
            self.db.audit(f"discord:{user_id}", "unauthorized", where)
            log.event(logger, "ignored an unauthorized user", user=user_id, where=where)

    def place(self, channel, who: Principal) -> dict:
        """The conversation record for a channel. Without a shared record, each person has their own in a plain channel."""
        conversations, guild = self.app.conversations, getattr(channel, "guild", None)
        if guild is None:
            return conversations.open("discord", str(channel.id), "Direct message", "dm")
        ident, name = str(channel.id), getattr(channel, "name", "") or "channel"
        common = {"creator": who.key, "guild_id": str(guild.id)}
        if parent := getattr(channel, "parent_id", None):
            above = conversations.find("discord", str(parent))
            return conversations.open("discord", ident, name, "thread", parent_channel=str(parent), project_id=above["project_id"] if above else None, **common)
        if conversations.find("discord", ident):
            return conversations.open("discord", ident)
        return conversations.open("discord", f"{ident}:{who.key}", f"#{name}", "channel", **common)

    def _addressed(self, message) -> tuple[bool, str]:
        """Is this server message for the agent? Also returns the text without the mention or prefix."""
        get, me, channel = self.cfg.get, self.client.user.id, message.channel
        text = message.content.strip()
        parent = getattr(channel, "parent_id", None)
        if get("discord.channel_ids") and not {channel.id, parent} & {int(i) for i in get("discord.channel_ids")}:
            return False, text
        mention, prefix = re.compile(rf"<@!?{me}>"), get("discord.prefix")
        if mention.search(text):
            return get("discord.respond_to_mentions"), mention.sub("", text).strip()
        if prefix and text.startswith(prefix):
            return True, text[len(prefix):].strip()
        answered = getattr(message.reference, "resolved", None) if message.reference else None
        if answered is not None and getattr(getattr(answered, "author", None), "id", None) == me:
            return get("discord.respond_to_replies"), text
        if parent and getattr(channel, "owner_id", None) == me:
            return get("discord.respond_in_threads"), text
        return bool({channel.id, parent} & {int(i) for i in get("discord.open_channel_ids")}), text

    async def on_message(self, message) -> None:
        if message.author.bot or message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        guild_id = message.guild.id if message.guild else None
        who = self.app.access.discord(message.author.id, guild_id)
        text = message.content.strip()
        if who is None:
            if guild_id is None:
                self.refuse(message.author.id, "direct message")
            return
        if guild_id is not None:
            addressed, text = self._addressed(message)
            if not addressed:
                return
        if not text and not message.attachments:
            return
        if self.db.one("SELECT 1 FROM messages WHERE external_id=?", (str(message.id),)):
            return  # seen before a reconnect
        if who.owner and self.app.signin.waiting("claude") and CODE.fullmatch(text):
            # The sign-in code, pasted as a message. It goes to the waiting program and is not kept as part of the conversation.
            await message.reply(await self.app.signin.submit("claude", text, who), mention_author=False)
            return
        try:
            self.app.access.check_quota(who)
        except Denied as exc:
            await message.reply(str(exc), mention_author=False)
            return
        files, limit = [], self.cfg.get("discord.max_attachment_mb")
        for item in message.attachments[:10]:
            if item.size > limit * 1048576:
                text += f"\n(the attachment {item.filename} was skipped: larger than {limit} MB)"
                continue
            try:
                files.append(self.app.store_upload(item.filename, await item.read(), item.content_type, who))
            except (discord.HTTPException, OSError) as exc:
                text += f"\n(the attachment {item.filename} could not be read: {type(exc).__name__})"
        task = self.app.receive(self.place(message.channel, who), text, files, who, str(message.id))
        self._streams[task["id"]] = {"message": None, "text": "", "shown": "", "edited": 0.0, "reply_to": message}

    async def _catch_up(self) -> None:
        """Read messages that arrived while the connection was down, in places used during the last week."""
        rows = self.db.all("SELECT c.external_id place, MAX(CAST(m.external_id AS INTEGER)) last FROM messages m JOIN conversations c ON c.id=m.conversation_id "
                           "WHERE c.channel='discord' AND c.status='active' AND m.external_id<>'' AND m.created>? GROUP BY c.external_id ORDER BY MAX(m.created) DESC LIMIT 20",
                           (time.time() - 7 * 86400,))
        places: dict[str, int] = {}
        for row in rows:
            ident = row["place"].partition(":")[0]
            places[ident] = max(places.get(ident, 0), row["last"])
        for ident, last in places.items():
            try:
                channel = self.client.get_channel(int(ident)) or await self.client.fetch_channel(int(ident))
                async for message in channel.history(after=discord.Object(last), limit=25, oldest_first=True):
                    await self.on_message(message)
            except (discord.HTTPException, OSError) as exc:
                logger.info("could not catch up in %s: %s", ident, exc)

    async def decide(self, interaction: discord.Interaction, ident: str, approve: bool) -> None:
        who = self.app.access.discord(interaction.user.id, interaction.guild_id)
        if who is None or not who.owner:
            self.refuse(interaction.user.id, "approval button")
            await interaction.response.send_message("Only the owner can decide this.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            text = await self.app.approvals.decide(ident, approve, who, f"discord:{interaction.user.id}")
        except ValueError as exc:
            text = str(exc)
        embed = interaction.message.embeds[0] if interaction.message.embeds else discord.Embed()
        embed.add_field(name="Outcome", value=text[:1000], inline=False)
        await interaction.edit_original_response(embed=embed, view=None)

    # Signing in to a provider
    async def signin_start(self, provider: str, who: Principal, actor: str) -> dict:
        """What to show for a new sign-in: {text, buttons}."""
        flow = await self.app.signin.start(provider, who, actor)
        link = [{"label": f"Open {flow['label']}'s page", "url": flow["url"]}] if len(flow["url"]) <= 512 else []  # Discord's limit for buttons
        where = "" if link else f"\n[Open {flow['label']}'s page](<{flow['url']}>)"
        until = f"\n-# Open until <t:{int(flow['expires'])}:t>. Only continue if you started this yourself."
        if flow["needs_code"]:
            return {"text": f"**Sign in to {flow['label']}**\n1. Open the page and sign in with the account that has your plan.\n2. Copy the code it shows.\n"
                            f"3. Press **Enter code** and paste it.{where}{until}",
                    "buttons": [*link, {"label": "Enter code", "id": f"signin:{provider}:code", "style": "primary"}]}
        return {"text": f"**Sign in to {flow['label']}**\n1. Open the page and sign in with the account that has your plan.\n2. Enter this code there:\n```\n{flow['user_code']}\n```"
                        f"I will tell you when it worked. If the page refuses the code, turn on device code sign-in in ChatGPT under Settings > Security.{where}{until}",
                "buttons": link}

    async def signin_button(self, interaction: discord.Interaction, provider: str, step: str) -> None:
        who = self.app.access.discord(interaction.user.id, interaction.guild_id)
        if who is None or not who.owner:
            self.refuse(interaction.user.id, "sign-in button")
            await interaction.response.send_message("Only the owner can sign in.", ephemeral=True)
            return
        if step == "code":
            if self.app.signin.waiting(provider):
                await interaction.response.send_modal(CodeForm(self, provider))
            else:
                await interaction.response.send_message("This sign-in is no longer open. Start a new one with `/login`.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            shown = await self.signin_start(provider, who, f"discord:{interaction.user.id}")
        except ValueError as exc:
            shown = {"text": f"⚠️ {exc}", "buttons": []}
        await interaction.followup.send(shown["text"], view=buttons_view(shown["buttons"]), ephemeral=True)

    async def signin_code(self, interaction: discord.Interaction, provider: str, code: str) -> None:
        who = self.app.access.discord(interaction.user.id, interaction.guild_id)
        if who is None or not who.owner:
            self.refuse(interaction.user.id, "sign-in form")
            await interaction.response.send_message("Only the owner can sign in.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            text = await self.app.signin.submit(provider, code, who)
        except ValueError as exc:
            text = f"⚠️ {exc}"
        await interaction.followup.send(text, ephemeral=True)

    # Streaming: one message per reply, edited at a steady pace
    async def _stream_loop(self) -> None:
        with self.app.bus.subscribe() as queue:
            while True:
                with contextlib.suppress(asyncio.TimeoutError):
                    event = await asyncio.wait_for(queue.get(), 1)
                    stream = self._streams.get(event.get("task_id", ""))
                    if stream:
                        if event["type"] == "chat.delta":
                            stream["text"] = event["text"] if stream.pop("fresh", False) else stream["text"] + event["text"]
                        elif event["type"] == "chat.message":
                            stream["fresh"] = True  # the next text starts a new message block
                        elif event["type"] == "tool.start":
                            stream["tool"] = event["tool"]
                now = time.time()
                for stream in list(self._streams.values()):
                    shown = (log.redact(stream["text"])[-LIMIT:] or "Working…") + (f"\n-# {stream['tool']}" if stream.get("tool") else "")
                    if shown == stream["shown"] or now - stream["edited"] < self.cfg.get("discord.stream_interval_s") or stream.get("done"):
                        continue
                    stream["edited"], stream["shown"] = now, shown
                    try:
                        if stream["message"] is None:
                            stream["message"] = await stream["reply_to"].reply(shown, mention_author=False)
                        else:
                            await stream["message"].edit(content=shown)
                    except discord.HTTPException as exc:
                        logger.debug("stream update failed: %s", exc)

    # Status messages: one per background task, edited in place in the task's own thread
    def progress_card(self, task: dict, level: str, private: bool) -> discord.Embed | None:
        """What a task is doing. The main agent reports for its subagents, which never post themselves."""
        children = self.db.all("SELECT * FROM tasks WHERE root_id=? AND parent_id IS NOT NULL ORDER BY created", (task["id"],))
        if level == "important" and task["state"] not in ("waiting", "failed") and not any(c["state"] == "failed" for c in children):
            return None
        plan, lines = json.loads(task["plan"]) if isinstance(task["plan"], str) else task["plan"], []
        marks = {"done": "☑", "in_progress": "▶", "dropped": "✖"}
        lines += [f"{marks.get(s['status'], '☐')} {s['title'][:120]}" for s in (plan or {}).get("steps", [])[:15]]
        if children:
            lines.append("**Subagents**")
            for c in children[-8:]:
                note = f": {(c['error'] or c['question'])[:120]}" if c["state"] in ("failed", "waiting") else f": {c['result'][:120]}" if c["result"] and level == "detailed" else ""
                lines.append(f"{ICONS[c['state']]} {c['role']}, {c['title'][:70]}{note}".replace("\n", " "))
        if level == "detailed" and task["state"] in ("running", "delegated"):
            calls = self.db.all("SELECT tool, ok, args FROM tool_calls WHERE root_id=? ORDER BY id DESC LIMIT 4", (task["id"],))[::-1]
            if calls:  # other people see which tools ran, not what they were given
                lines.append("**Latest actions**")
                lines += [f"{'✓' if c['ok'] else '✗'} {c['tool']}" + (f" `{c['args'][:80].replace('`', '')}`" if private else "") for c in calls]
        words = {"pending": "Accepted", "planning": "Planning", "running": "Working", "delegated": "Subagents are working", "waiting": "Waiting",
                 "completed": "Completed", "failed": "Failed", "cancelled": "Cancelled"}
        state = words[task["state"]] + (f": {task['wait_reason'].replace('_', ' ')}" if task["wait_reason"] and task["state"] == "waiting" else "")
        embed = discord.Embed(title=f"{ICONS[task['state']]} {task['title']}"[:250], description=log.redact("\n".join([f"**{state}**", *lines]))[:3900],
                              color=COLORS.get(task["state"], 0x4A6FA5))
        return embed.set_footer(text=f"{task['id']}{' · ' + task['model_used'] if task['model_used'] else ''}")

    async def _status_loop(self) -> None:
        shown_presence, pages_at, accounts = "", 0.0, self.app.access.accounts()
        while True:
            await asyncio.sleep(5)
            if not self.connected():
                shown_presence = ""
                continue
            try:
                await self.update_status_messages()
                if accounts != (accounts := self.app.access.accounts()):
                    await self.look_around()
                if time.time() - pages_at > 60:
                    pages_at = time.time()
                    await self.update_pages()
                if (presence := self.presence_text()) != shown_presence:
                    shown_presence = presence
                    await self.client.change_presence(activity=discord.CustomActivity(name=presence) if presence else None)
            except Exception:
                logger.exception("status update failed")

    async def update_status_messages(self) -> None:
        now, wait = time.time(), self.cfg.get("notifications.progress_interval_s")
        rows = self.db.all(
            "SELECT t.*, c.external_id, c.kind place, s.message_id, s.channel_id, s.shown, s.updated shown_at FROM tasks t JOIN conversations c ON c.id=t.conversation_id "
            "LEFT JOIN status_messages s ON s.task_id=t.id WHERE c.channel='discord' AND t.parent_id IS NULL AND t.kind='task' "
            f"AND (t.state IN ({','.join('?' * len(OPEN))}) OR (s.task_id IS NOT NULL AND s.shown NOT LIKE 'end%' AND t.finished>?))", (*OPEN, now - 86400))
        for task in rows:
            conv = self.app.conversations.get(task["conversation_id"])
            level = self.app.overrides.get("notifications.progress", task=task, conversation=conv)
            if level == "off" or (task["shown_at"] and now - task["shown_at"] < wait and task["state"] in OPEN):
                continue
            card = self.progress_card(task, level, task["place"] == "dm")
            if card is None:
                continue
            shown = ("" if task["state"] in OPEN else "end ") + f"{card.title}\n{card.description}\n{card.footer.text}"
            if shown == task["shown"]:
                continue
            try:
                channel = await self._destination(task["external_id"])
                if task["message_id"]:
                    await channel.get_partial_message(int(task["message_id"])).edit(embed=card)
                    self.db.update("status_messages", {"task_id": task["id"]}, shown=shown, updated=now)
                else:
                    message = await channel.send(embed=card)
                    self.db.insert("status_messages", task_id=task["id"], channel_id=str(channel.id), message_id=str(message.id), shown=shown, updated=now)
            except (discord.HTTPException, Gone, OSError) as exc:
                logger.info("status message for %s failed: %s", task["id"], exc)
                if task["message_id"]:
                    self.db.update("status_messages", {"task_id": task["id"]}, updated=now, shown="end" if isinstance(exc, (discord.NotFound, Gone)) else task["shown"])

    async def update_pages(self) -> None:
        """Live pages, such as the task board. They show the owner's work, so nobody else may see the channel."""
        guild = self.client.get_guild(int(self.cfg.get("discord.guild_id") or 0))
        for name, page in self.cfg.get("workspace.live_pages").items() if guild else ():
            channel = next((c for c in guild.text_channels if c.name == name), None)
            if channel is None or not self.for_the_owner(channel):
                continue
            key, text = f"page:{page}", log.redact(self.commands.page(page))[:3900]
            row = self.db.one("SELECT * FROM status_messages WHERE task_id=?", (key,))
            if row and row["shown"] == text and row["channel_id"] == str(channel.id):
                continue
            embed = discord.Embed(description=text, color=0x4A6FA5)
            try:
                if row and row["channel_id"] == str(channel.id):
                    try:
                        await channel.get_partial_message(int(row["message_id"])).edit(embed=embed)
                        self.db.update("status_messages", {"task_id": key}, shown=text, updated=time.time())
                        continue
                    except discord.NotFound:
                        pass  # someone deleted it; post a new one
                message = await channel.send(embed=embed)
                self.db.execute("INSERT OR REPLACE INTO status_messages(task_id, channel_id, message_id, shown, updated) VALUES(?,?,?,?,?)",
                                (key, str(channel.id), str(message.id), text, time.time()))
            except discord.HTTPException as exc:
                logger.info("page %s was not updated: %s", page, exc)

    def presence_text(self) -> str:
        """General enough for everyone in the server to read."""
        if not self.cfg.get("discord.presence"):
            return ""
        if self.app.approvals.listing() or self.db.scalar("SELECT COUNT(*) FROM tasks WHERE state='waiting' AND wait_reason IN ('question','auth','credentials')"):
            return "Needs attention"
        roles = {r["role"] for r in self.db.all("SELECT DISTINCT role FROM tasks WHERE state IN ('planning','running','delegated') AND kind<>'chat'")}
        if roles:
            return "Researching" if roles <= {"researcher", "browser"} else "Running a task"
        return "Working" if self.db.scalar("SELECT COUNT(*) FROM tasks WHERE state='running'") else "Idle"

    # Outgoing: the outbox survives restarts and disconnects
    async def _deliver_loop(self) -> None:
        with self.app.bus.subscribe() as queue:
            while True:
                if self.connected():
                    await self.flush()
                with contextlib.suppress(asyncio.TimeoutError):
                    while (await asyncio.wait_for(queue.get(), 5))["type"] != "outbox":
                        pass

    async def flush(self) -> None:
        for row in self.db.all("SELECT * FROM outbox WHERE channel='discord' AND status='pending' AND not_before<=? ORDER BY id LIMIT 50", (time.time(),)):
            attempts = row["attempts"] + 1
            try:
                await self._send(row["target"], json.loads(row["payload"]))
                self.db.update("outbox", {"id": row["id"]}, status="sent", sent=time.time())
            except (discord.NotFound, discord.Forbidden, Gone) as exc:
                # The place is gone or closed to us. The owner's messages go to the owner; a member's message goes nowhere else.
                again = bool(row["target"] and row["private"])
                self.db.update("outbox", {"id": row["id"]}, target="" if again else row["target"], status="pending" if again else "failed", attempts=attempts, error=str(exc)[:200])
            except (discord.HTTPException, OSError, asyncio.TimeoutError) as exc:
                self.db.update("outbox", {"id": row["id"]}, attempts=attempts, error=str(exc)[:200], status="failed" if attempts >= 8 else "pending")
                logger.warning("discord delivery failed (attempt %s): %s", attempts, exc)
                return  # keep the order; try again on the next round

    async def _destination(self, target: str):
        """'' is the owner's direct messages, '#name' a channel of the server, anything else a channel or thread ID."""
        owner = int(self.cfg.get("access.owner_id"))
        if not target:
            user = self.client.get_user(owner) or await self.client.fetch_user(owner)
            return user.dm_channel or await user.create_dm()
        if target.startswith("#"):
            guild = self.client.get_guild(int(self.cfg.get("discord.guild_id") or 0))
            found = next((c for c in guild.text_channels if c.name == target[1:]), None) if guild else None
            if not found:
                raise Gone(f"there is no channel {target}")
            return found
        ident = int(target.partition(":")[0])
        channel = self.client.get_channel(ident) or await self.client.fetch_channel(ident)
        guild = getattr(channel, "guild", None)
        if guild is not None and guild.id != int(self.cfg.get("discord.guild_id") or 0):
            raise Gone("the channel is not in the configured server")
        if guild is None and getattr(getattr(channel, "recipient", None), "id", owner) not in self.app.access.accounts():
            raise Gone("not the owner's direct messages")
        return channel

    async def _send(self, target: str, payload: dict) -> None:
        channel, text = await self._destination(target), payload["text"]
        if payload["kind"] == "file":
            path = Path(payload["file"])
            if not path.is_file():
                await channel.send(f"{text}\n(the file {path.name} no longer exists)")
            elif path.stat().st_size > MAX_UPLOAD:
                await channel.send(f"{text}\n`{path.name}` is too large for Discord. It is available in the dashboard.")
            else:
                await channel.send(text or None, file=discord.File(path))
            return
        stream = self._streams.pop(payload["task_id"], None) if payload["kind"] == "chat" or payload["state"] == "waiting" else None
        if stream:
            stream["done"] = True
        if payload["kind"] == "chat" or (stream and stream["message"]):
            parts = split(text + (f"\n-# {payload['note']}" if payload.get("note") else ""))
            if stream and stream["message"] is not None:
                await stream["message"].edit(content=parts.pop(0))
            for part in parts:
                await channel.send(part)
            return
        title = payload["title"] or ("" if payload["kind"] == "notice" else "Castellan")
        embed = discord.Embed(title=title[:250] or None, description=text[:3900], color=COLORS.get(payload["state"], 0x4A6FA5))
        if payload["task_id"]:
            embed.set_footer(text=" · ".join(p for p in (payload["task_id"], payload["state"]) if p))
        extra = {}
        if payload.get("buttons"):
            extra["view"] = buttons_view(payload["buttons"])
        await channel.send(embed=embed, **extra)
        if len(text) > 3900:
            for part in split(text[3900:]):
                await channel.send(part)


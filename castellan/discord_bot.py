"""Discord interface. Only allowlisted owners get any response at all."""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from pathlib import Path

import discord
from discord import app_commands

from . import log
from .commands import Commands

logger = log.get("discord")
LIMIT = 1900
MAX_UPLOAD = 9_500_000
COLORS = {"completed": 0x2E9E6B, "failed": 0xC8453B, "waiting": 0xC98A1B}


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


class DiscordBot:
    def __init__(self, app):
        self.app, self.cfg, self.db = app, app.cfg, app.db
        self.commands = Commands(app)
        self.client: discord.Client | None = None
        self.state = "not started"
        self._streams: dict[str, dict] = {}  # chat task id -> live message
        self._closing = False

    @property
    def owners(self) -> set[int]:
        return {int(i) for i in self.cfg.get("discord.owner_ids")}

    def is_owner(self, user_id: int) -> bool:
        return user_id in self.owners

    async def run(self) -> None:
        """Stay connected. discord.py resumes dropped connections; this restarts the client when it gives up."""
        delay = 5
        while not self._closing:
            token = self.cfg.secrets.get("DISCORD_TOKEN")
            if not self.cfg.get("discord.enabled") or not token or not self.owners:
                self.state = "disabled" if not self.cfg.get("discord.enabled") else "needs a bot token and an owner id"
                await asyncio.sleep(5)
                continue
            self.state = "connecting"
            self.client = self._build()
            workers = [asyncio.create_task(self._deliver_loop()), asyncio.create_task(self._stream_loop())]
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
        intents = discord.Intents.default()
        intents.message_content = True
        client = discord.Client(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        tree = app_commands.CommandTree(client)
        self._register(tree)

        @client.event
        async def on_ready():
            self.state = f"connected as {client.user}"
            log.event(logger, "discord ready", user=str(client.user))
            guild = self.cfg.get("discord.guild_id")
            try:
                if guild:
                    target = discord.Object(guild)
                    tree.copy_global_to(guild=target)
                    await tree.sync(guild=target)
                await tree.sync()
            except discord.HTTPException as exc:
                logger.warning("slash command sync failed: %s", exc)

        @client.event
        async def on_message(message: discord.Message):
            await self.on_message(message)

        return client

    # Incoming
    async def on_message(self, message) -> None:
        if message.author.bot:
            return
        direct = message.guild is None
        mentioned = self.client.user in message.mentions
        channel_id = message.channel.id
        parent_id = getattr(message.channel, "parent_id", None)
        listening = direct or mentioned or {channel_id, parent_id} & set(self.cfg.get("discord.channel_ids")) \
            or (parent_id and self.db.one("SELECT 1 FROM conversations WHERE channel='discord' AND external_id=?", (str(channel_id),)))
        if not listening:
            return
        if not self.is_owner(message.author.id):
            self.db.audit(f"discord:{message.author.id}", "unauthorized.message", f"channel {channel_id}")
            log.event(logger, "ignored a message from an unauthorized user", user=message.author.id)
            return
        text = re.sub(rf"<@!?{self.client.user.id}>", "", message.content).strip()
        files = []
        for item in message.attachments:
            if item.size > 50_000_000:
                text += f"\n(attachment {item.filename} was skipped: over 50 MB)"
                continue
            files.append(self.app.store_upload(item.filename, await item.read(), item.content_type))
        if not text and not files:
            return
        title = getattr(message.channel, "name", "") or "Direct message"
        task = self.app.receive(self.app.conversation("discord", str(channel_id), title), text, files)
        self._streams[task["id"]] = {"channel": message.channel, "message": None, "text": "", "shown": "", "edited": 0.0, "reply_to": message}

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
                    shown = (stream["text"][-LIMIT:] or "Working…") + (f"\n-# {stream['tool']}" if stream.get("tool") else "")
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
        for row in self.db.all("SELECT * FROM outbox WHERE channel='discord' AND status='pending' ORDER BY id LIMIT 50"):
            try:
                await self._send(row["target"], json.loads(row["payload"]))
                self.db.update("outbox", {"id": row["id"]}, status="sent", sent=time.time())
            except (discord.NotFound, discord.Forbidden) as exc:
                status = "failed"
                if row["target"]:  # the channel is gone or closed to us: fall back to the owner
                    self.db.update("outbox", {"id": row["id"]}, target="", error=str(exc)[:200])
                    status = "pending"
                self.db.update("outbox", {"id": row["id"]}, status=status, attempts=row["attempts"] + 1, error=str(exc)[:200])
            except (discord.HTTPException, OSError, asyncio.TimeoutError) as exc:
                attempts = row["attempts"] + 1
                self.db.update("outbox", {"id": row["id"]}, attempts=attempts, error=str(exc)[:200], status="failed" if attempts >= 8 else "pending")
                logger.warning("discord delivery failed (attempt %s): %s", attempts, exc)
                return  # keep the order; try again on the next round

    async def _destination(self, target: str):
        ident = int(target) if target else self.cfg.get("discord.notify_channel_id")
        if ident:
            return self.client.get_channel(ident) or await self.client.fetch_channel(ident)
        owner = self.cfg.get("discord.owner_ids")[0]
        user = self.client.get_user(int(owner)) or await self.client.fetch_user(int(owner))
        return user.dm_channel or await user.create_dm()

    async def _send(self, target: str, payload: dict) -> None:
        channel, text = await self._destination(target), payload["text"]
        if payload["kind"] == "file":
            path = Path(payload["file"])
            if not path.is_file():
                await channel.send(f"{text}\n(the file {path.name} no longer exists)")
            elif path.stat().st_size > MAX_UPLOAD:
                await channel.send(f"{text}\n`{path.name}` is too large for Discord. It is at `{path}` and in the dashboard.")
            else:
                await channel.send(text or None, file=discord.File(path))
            return
        if payload["kind"] == "chat":
            parts = split(text)
            stream = self._streams.pop(payload["task_id"], None)
            if stream:
                stream["done"] = True
                if stream["message"] is not None:
                    await stream["message"].edit(content=parts.pop(0))
            for part in parts:
                await channel.send(part)
            return
        embed = discord.Embed(title=(payload["title"] or "Castellan")[:250], description=text[:3900], color=COLORS.get(payload["state"], 0x4A6FA5))
        if payload["task_id"]:
            embed.set_footer(text=f"{payload['task_id']} · {payload['state']}")
        await channel.send(embed=embed)
        if len(text) > 3900:
            for part in split(text[3900:]):
                await channel.send(part)

    # Slash commands
    def _register(self, tree: app_commands.CommandTree) -> None:
        run = self.commands

        async def gate(interaction: discord.Interaction) -> bool:
            if self.is_owner(interaction.user.id):
                self.db.audit(f"discord:{interaction.user.id}", "command", str(interaction.command and interaction.command.name))
                return True
            self.db.audit(f"discord:{interaction.user.id}", "unauthorized.command", str(interaction.command and interaction.command.name))
            await interaction.response.send_message("You are not authorized to use this agent.", ephemeral=True)
            return False

        tree.interaction_check = gate

        async def answer(interaction: discord.Interaction, call) -> None:
            await interaction.response.defer(ephemeral=interaction.guild is not None)
            try:
                text = call()
                text = await text if asyncio.iscoroutine(text) else text
            except (ValueError, KeyError) as exc:
                text = f"⚠️ {exc}"
            for part in split(text):
                await interaction.followup.send(part, ephemeral=interaction.guild is not None)

        def actor(i: discord.Interaction) -> str:
            return f"discord:{i.user.id}"

        @tree.command(name="help", description="What I can do")
        async def help_(i: discord.Interaction):
            await answer(i, run.help)

        @tree.command(name="status", description="Health, model and load")
        async def status(i: discord.Interaction):
            await answer(i, run.status)

        @tree.command(name="tasks", description="List recent tasks")
        @app_commands.describe(state="Only this state, e.g. running or failed")
        async def tasks(i: discord.Interaction, state: str = ""):
            await answer(i, lambda: run.tasks(state))

        @tree.command(name="task", description="Start a background task, inspect one, or answer its question")
        @app_commands.describe(objective="Start a task with this objective", id="Task to inspect or answer", answer="Your answer to the task's question")
        async def task(i: discord.Interaction, objective: str = "", id: str = "", answer: str = ""):
            def call():
                if id and answer:
                    self.app.orchestrator.answer(id, answer, actor(i))
                    return f"Answer passed to `{id}`."
                if id:
                    return run.task(id)
                if not objective:
                    raise ValueError("give an objective or a task id")
                conv = self.app.conversation("discord", str(i.channel_id))
                created = self.app.orchestrator.submit(objective, conversation_id=conv["id"])
                return f"Started `{created['id']}`. I will report here when it ends."

            await answer_(i, call)

        answer_ = answer

        def control(action: str, description: str):
            @tree.command(name=action, description=description)
            async def command(i: discord.Interaction, id: str):
                await answer(i, lambda: run.control(action, id, actor(i)))

        control("cancel", "Cancel a task")
        control("pause", "Pause a task")
        control("resume", "Resume a paused, failed or cancelled task")

        @tree.command(name="agents", description="Agents that are running now")
        async def agents(i: discord.Interaction):
            await answer(i, run.agents)

        @tree.command(name="model", description="Show or switch the model")
        @app_commands.describe(name="auto, claude, ollama/<model> or openrouter/<model>")
        async def model(i: discord.Interaction, name: str = ""):
            await answer(i, lambda: run.model(name, actor(i)))

        @tree.command(name="models", description="Available models")
        async def models(i: discord.Interaction):
            await answer(i, run.models)

        @tree.command(name="memory", description="Search long-term memory")
        async def memory(i: discord.Interaction, query: str = ""):
            await answer(i, lambda: run.memory(query))

        @tree.command(name="skills", description="Installed skills")
        async def skills(i: discord.Interaction):
            await answer(i, run.skills)

        @tree.command(name="tools", description="Available tools")
        async def tools(i: discord.Interaction):
            await answer(i, run.tools)

        @tree.command(name="heartbeat", description="Show the last heartbeat or run one")
        async def heartbeat(i: discord.Interaction, run_now: bool = False):
            await answer(i, lambda: run.heartbeat(run_now))

        @tree.command(name="logs", description="Recent log lines")
        async def logs(i: discord.Interaction, count: int = 15, errors_only: bool = False):
            await answer(i, lambda: run.logs(count, errors_only))

        @tree.command(name="new", description="Start this conversation over; long-term memory stays")
        async def new(i: discord.Interaction):
            def call():
                self.app.reset_conversation(self.app.conversation("discord", str(i.channel_id)))
                return "Fresh start."

            await answer(i, call)

        @tree.command(name="restart", description="Restart the agent; running tasks resume")
        async def restart(i: discord.Interaction):
            await answer(i, lambda: "Restarting. Running tasks will continue.")
            self.app.request_stop(restart=True)

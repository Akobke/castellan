"""The #thinking channel: what the agent says to itself while it works.

Agents explain their next step in a sentence or two before they act. In a chat that text used to vanish behind the answer, and in a
background task nobody saw it. Here each piece of work gets one message that grows with it. These are the agent's own words and the
names of the tools it used, not the model's hidden reasoning, and no extra model call is made.
"""
from __future__ import annotations

import asyncio
import contextlib
import time

import discord

from . import log
from .surface import SurfaceError

logger = log.get("thinking")
ENDED = ("completed", "failed", "cancelled")
EVERY = 5  # seconds between edits of one message


class Thinking:
    def __init__(self, bot):
        self.bot, self.app, self.db = bot, bot.app, bot.db
        self.work: dict[str, dict] = {}  # root task -> what to show

    async def loop(self) -> None:
        with self.app.bus.subscribe() as queue:
            while True:
                with contextlib.suppress(asyncio.TimeoutError):
                    self.hear(await asyncio.wait_for(queue.get(), 1))
                    while not queue.empty():
                        self.hear(queue.get_nowait())
                try:
                    await self.show()
                except Exception:
                    logger.exception("the thinking channel was not updated")

    def hear(self, event: dict) -> None:
        kind, ident = event["type"], event.get("task_id", "")
        if kind not in ("chat.message", "task.note", "tool.start", "task.state") or not self.app.cfg.get("workspace.thinking_channel"):
            return
        task = self.db.one("SELECT id, root_id, role FROM tasks WHERE id=?", (ident,))
        root = task and self.db.one("SELECT id, title, creator, conversation_id, kind FROM tasks WHERE id=?", (task["root_id"],))
        if not root or root["creator"] != "owner" or root["kind"] in ("heartbeat", "maintenance"):
            return
        if kind == "task.state":
            if event["state"] in ENDED and (work := self.work.get(root["id"])):
                work["next"].pop(ident, None)  # the last words are the answer, which is delivered elsewhere
                if ident == root["id"]:
                    work["end"] = event["state"]
            return
        if event.get("agent") == "verifier":
            return
        work = self.work.setdefault(root["id"], {"root": root, "notes": [], "next": {}, "message": None, "shown": "", "edited": 0.0, "end": ""})
        if kind == "tool.start":
            self._keep(work, ident)
            if work["notes"]:
                tools = work["notes"][-1]["tools"]
                tools[event["tool"]] = tools.get(event["tool"], 0) + 1
        elif text := event["text"].strip():
            self._keep(work, ident)
            work["next"][ident] = {"who": task["role"] if ident != root["id"] else "", "text": text, "tools": {}}

    @staticmethod
    def _keep(work: dict, ident: str) -> None:
        """Something followed this text, so it was a thought on the way and not the answer."""
        note = work["next"].pop(ident, None)
        if note and not note["text"].startswith(("{", "[")):  # plans and verdicts in JSON are shown elsewhere
            work["notes"].append(note)

    def render(self, work: dict) -> str:
        blocks = []
        for note in work["notes"]:
            text = note["text"] if len(note["text"]) <= 700 else note["text"][:700].rstrip() + "…"
            used = ", ".join(f"{t} ×{n}" if n > 1 else t for t, n in note["tools"].items()).replace("_", "\\_")
            blocks.append((f"**{note['who']}:** " if note["who"] else "") + text + (f"\n*{used}*" if used else ""))
        while len(blocks) > 1 and sum(len(b) + 2 for b in blocks) > 3600:
            blocks.pop(0)
        return log.redact("\n\n".join((["…"] if len(blocks) < len(work["notes"]) else []) + blocks))[:3900]

    async def show(self) -> None:
        now = time.time()
        for ident, work in list(self.work.items()):
            text = self.render(work) if work["notes"] else ""
            shown = text and f"{work['end']}\n{text}"
            if shown == work["shown"]:
                if work["end"]:
                    del self.work[ident]
                continue
            if not self.bot.connected() or (now - work["edited"] < EVERY and not work["end"]):
                continue
            work["edited"] = now
            conv = self.app.conversations.load(work["root"]["conversation_id"])
            embed = discord.Embed(title=log.redact(work["root"]["title"])[:250], description=text, color=0xF09AB8, url=self.app.surfaces.link(conv) or None if conv else None)
            embed.set_footer(text=" · ".join(p for p in (ident, work["end"] or "working") if p))
            try:
                if work["message"] is None:
                    channel = await self.bot.standard_channel(self.app.cfg.get("workspace.thinking_channel"))
                    if not self.bot.for_the_owner(channel):
                        del self.work[ident]
                        continue
                    work["message"] = await channel.send(embed=embed)
                else:
                    await work["message"].edit(embed=embed)
                work["shown"] = shown
            except (SurfaceError, discord.HTTPException, OSError) as exc:
                logger.info("no thoughts shown for %s: %s", ident, exc)
                if work["end"] or isinstance(exc, SurfaceError):
                    del self.work[ident]

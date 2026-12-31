"""What the agent needs from a chat platform, and the platforms that are there. Discord and Telegram implement it; another one only has to
provide a `Surface` and a line in PLATFORMS.

Several can be in use at once. A conversation belongs to one of them (its `channel` column), and answers go back there. Conversations,
projects, tasks and the outbox live in the database and never depend on a surface being connected.
Places are plain string IDs. Every method raises SurfaceError with a sentence the agent can pass on.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from typing import Iterator

from . import log

logger = log.get("surface")


class SurfaceError(ValueError):
    pass


class Gone(Exception):
    """The place a message was meant for is not available."""


class Later(Exception):
    """Nothing can be sent for some seconds. It is not the message's fault."""

    def __init__(self, seconds: float):
        super().__init__(f"trying again in {seconds:.0f} seconds")
        self.seconds = seconds


def split(text: str, limit: int) -> list[str]:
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


def _discord(cfg) -> bool:
    return bool(cfg.get("discord.enabled") and cfg.secrets.get("DISCORD_TOKEN") and cfg.get("access.owner_id"))


def _telegram(cfg) -> bool:
    return bool(cfg.get("telegram.enabled") and cfg.secrets.get("TELEGRAM_TOKEN") and cfg.get("access.telegram_id"))


# name -> how it is written, and whether the configuration is complete. Also read by `castellan verify`, where no agent runs.
PLATFORMS = {"discord": ("Discord", _discord), "telegram": ("Telegram", _telegram)}


class Surface:
    name = "none"
    label = "the chat platform"
    can: frozenset[str] = frozenset()  # "channels": a server with channels to create and write in; "threads": a task can get a place of its own
    state = "not started"
    app = None
    hold_until = 0.0  # the platform asked for a pause

    def configured(self) -> bool:
        """Set up by the owner. It may still be disconnected."""
        return self.name in PLATFORMS and PLATFORMS[self.name][1](self.app.cfg)

    def connected(self) -> bool:
        return False

    async def run(self) -> None:
        """Stay connected until close()."""

    async def close(self) -> None:
        pass

    # Outgoing: the outbox survives restarts and disconnects
    async def deliver_loop(self) -> None:
        with self.app.bus.subscribe() as queue:
            while True:
                if self.connected():
                    await self.flush()
                    await self.show_decisions()
                with contextlib.suppress(asyncio.TimeoutError):
                    while (await asyncio.wait_for(queue.get(), 5))["type"] not in ("outbox", "approval"):
                        pass

    async def flush(self) -> None:
        db = self.app.db
        if time.time() < self.hold_until:
            return
        for row in db.all("SELECT * FROM outbox WHERE channel=? AND status='pending' AND not_before<=? ORDER BY id LIMIT 50", (self.name, time.time())):
            attempts, payload = row["attempts"] + 1, json.loads(row["payload"])
            try:
                ident = await self.send(row["target"], payload)
                db.update("outbox", {"id": row["id"]}, status="sent", sent=time.time(), sent_id=ident or "")
            except Later as exc:
                self.hold_until = time.time() + exc.seconds
                db.update("outbox", {"id": row["id"]}, payload=payload, error=str(exc))  # `payload` knows how much of it arrived
                return
            except Gone as exc:
                # The place is gone or closed to us. The owner's messages go to the owner; a member's message goes nowhere else.
                again = bool(row["target"] and row["private"])
                place = {"channel": self.app.notifier.direct()[0], "target": ""} if again else {}
                db.update("outbox", {"id": row["id"]}, status="pending" if again else "failed", attempts=attempts, error=str(exc)[:200], **place)
            except Exception as exc:
                db.update("outbox", {"id": row["id"]}, payload=payload, attempts=attempts, error=log.redact(str(exc))[:200], status="failed" if attempts >= 8 else "pending")
                logger.warning("%s delivery failed (attempt %s): %s", self.name, attempts, exc)
                return  # keep the order; try again on the next round

    async def send(self, target: str, payload: dict) -> str | None:
        """Deliver one message and return its ID. '' is the owner's direct messages. Raises Gone when the place no longer exists, and
        Later when the platform wants a pause; `payload` may note how much was sent."""
        raise SurfaceError("no chat platform is connected")

    async def show_decisions(self) -> None:
        """Requests with buttons that were decided, here or elsewhere, or that expired: show the outcome and take the buttons away."""
        db = self.app.db
        for row in db.all("SELECT * FROM outbox WHERE channel=? AND status='sent' AND sent_id<>'' AND payload LIKE '%approval:%'", (self.name,)):
            found = re.search(r'"approval:(\w+):yes"', row["payload"])
            request = db.one("SELECT * FROM approvals WHERE id=?", (found[1],)) if found else None
            if request and (request["state"] == "pending" or request["state"] != "expired" and not request["outcome"] and time.time() - request["decided"] < 600):
                continue  # open, or being carried out
            try:
                if request:
                    await self.show_outcome(row, "Expired without an answer." if request["state"] == "expired" else request["outcome"] or f"{request['state'].capitalize()}.")
                db.update("outbox", {"id": row["id"]}, sent_id="")
            except Exception as exc:
                logger.info("%s: a decided request is not marked yet: %s", self.name, exc)
                return

    async def show_outcome(self, row: dict, outcome: str) -> None:
        """Mark a delivered request as decided. Must be safe to repeat."""

    # Incoming
    def refuse(self, user_id: int, where: str) -> None:
        """Record an unauthorized attempt, at most once an hour per person and place, without the content."""
        key = (user_id, where)
        if time.time() - self._refused.get(key, 0) > 3600:
            if len(self._refused) > 5000:
                self._refused.clear()
            self._refused[key] = time.time()
            self.app.db.audit(f"{self.name}:{user_id}", "unauthorized", where)
            log.event(logger, "ignored an unauthorized user", platform=self.name, user=user_id, where=where)

    # A server with channels, for platforms that have one
    def server_id(self) -> str:
        return ""

    async def setup(self) -> str:
        """Create the configured categories and channels that are missing. Safe to repeat."""
        raise SurfaceError("no chat platform is connected")

    async def create_thread(self, channel_id: str, name: str, opening: str, private: bool = False) -> str:
        raise SurfaceError("no chat platform is connected")

    async def create_channel(self, name: str, category: str, topic: str = "", owner_only: bool = False) -> str:
        raise SurfaceError("no chat platform is connected")

    async def note(self, name: str, text: str, topic: str = "", thread: str = "") -> tuple[str, str]:
        """Post in a standard channel, or in the thread for a topic. Returns (channel ID, thread ID or "")."""
        raise SurfaceError("no chat platform is connected")

    async def manage(self, action: str, channel_id: str, **values) -> str:
        """rename, topic, move, archive, reopen, delete, pin, react, edit, delete_message, create_category, post"""
        raise SurfaceError("no chat platform is connected")

    async def structure(self) -> str:
        raise SurfaceError("no chat platform is connected")

    def link(self, conversation: dict) -> str:
        return ""


class Surfaces:
    """The platforms of a running agent. Without one, everything else keeps working."""

    def __init__(self):
        self._all: dict[str, Surface] = {}

    def __iter__(self) -> Iterator[Surface]:
        return iter(self._all.values())

    def __len__(self) -> int:
        return len(self._all)

    def add(self, surface: Surface) -> Surface:
        self._all[surface.name] = surface
        return surface

    def get(self, name: str) -> Surface:
        return self._all.get(name) or Surface()

    def owns(self, conv: dict) -> bool:
        """False for conversations in the dashboard, which need no delivery."""
        return conv["channel"] in self._all or conv["channel"] in PLATFORMS

    def of(self, conv: dict) -> Surface:
        return self.get(conv["channel"])

    def link(self, conv: dict) -> str:
        return self.of(conv).link(conv)

    def channels(self) -> Surface:
        """The platform with the server: notes, #channel routes and new channels belong there."""
        return next((s for s in self if "channels" in s.can), None) or Surface()

    def status(self) -> list[dict]:
        return [{"name": s.name, "label": s.label, "state": s.state, "configured": s.configured(), "connected": s.connected()} for s in self]

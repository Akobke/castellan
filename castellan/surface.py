"""What the agent needs from a chat platform. Discord implements it today; another one only has to provide this class.

Conversations, projects, tasks and the outbox live in the database and never depend on a surface being connected.
Channels are plain string IDs. Every method raises SurfaceError with a sentence the agent can pass on.
"""
from __future__ import annotations


class SurfaceError(ValueError):
    pass


class Surface:
    name = "none"

    def connected(self) -> bool:
        return False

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

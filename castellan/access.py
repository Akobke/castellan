"""Who is asking, and what they may do. Every interface and every tool call goes through here.

Only the owner is served. The owner is recognised by the immutable user ID of one of their Discord accounts or of their
Telegram account, a dashboard session or the local command line; nothing in a prompt or a message changes that. Records of guests from earlier versions keep their
creator, `member:<id>`. Such a principal can start nothing and use nothing, which the checks below enforce.
"""
from __future__ import annotations

from dataclasses import dataclass


class Denied(ValueError):
    """The person is known but not allowed to do this."""


@dataclass(frozen=True)
class Principal:
    kind: str  # owner | member
    id: str = ""  # Discord user ID for members
    name: str = ""

    @property
    def key(self) -> str:
        return "owner" if self.kind == "owner" else f"member:{self.id}"

    @property
    def owner(self) -> bool:
        return self.kind == "owner"


OWNER = Principal("owner", name="owner")


def from_key(key: str, name: str = "") -> Principal:
    return OWNER if key == "owner" else Principal("member", key.partition(":")[2], name)


class Access:
    def __init__(self, cfg, db):
        self.cfg, self.db = cfg, db

    # Identity
    def discord(self, user_id: int, guild_id: int | None) -> Principal | None:
        """The principal behind a Discord user ID, or None when they must be ignored."""
        home = int(self.cfg.get("discord.guild_id") or 0)
        if guild_id is not None and (not home or int(guild_id) != home):
            return None  # another server, even when the owner writes there
        return OWNER if int(user_id) in self.accounts() else None

    def telegram(self, user_id: int, chat_type: str, chat_id: int) -> Principal | None:
        """The principal behind a Telegram user ID, or None. Only the private chat with the paired account counts."""
        owner = int(self.cfg.get("access.telegram_id") or 0)
        return OWNER if owner and user_id == owner and chat_type == "private" and chat_id == owner else None

    def accounts(self) -> list[int]:
        """The owner's Discord accounts, the main one first."""
        main = int(self.cfg.get("access.owner_id") or 0)
        return list(dict.fromkeys([main, *map(int, self.cfg.get("access.accounts"))])) if main else []

    def require_owner(self, who: Principal, what: str = "do this") -> None:
        if not who.owner:
            self.db.audit(who.key, "denied", what)
            raise Denied(f"Only the owner can {what}.")

    # Tools and providers
    def groups(self, who: Principal, wanted: list[str]) -> list[str]:
        return list(wanted) if who.owner else []

    def tool(self, who: Principal, tool) -> bool:
        return tool.name not in self.cfg.get("tools.disabled") and who.owner

    def provider(self, who: Principal, name: str) -> str:
        """Why this person may not use a provider, or an empty string."""
        return "" if who.owner or name == "local" else "for the owner only"

    def check_quota(self, who: Principal) -> None:
        if not who.owner:
            raise Denied("Only the owner can use this agent.")

    # Records
    def shared_projects(self) -> list[str]:
        return [r["id"] for r in self.db.all("SELECT id FROM projects WHERE visibility='shared'")]

    def see_project(self, who: Principal, project: dict) -> bool:
        return who.owner or project["creator"] == who.key or project["visibility"] == "shared"

    def edit_project(self, who: Principal, project: dict) -> bool:
        return who.owner or project["creator"] == who.key

    def see_conversation(self, who: Principal, conv: dict) -> bool:
        if who.owner or conv["creator"] == who.key or conv["visibility"] in ("server", "public"):
            return True
        return conv["visibility"] == "project" and conv["project_id"] in self.shared_projects()

    def see_task(self, who: Principal, task: dict) -> bool:
        return who.owner or task["creator"] == who.key or bool(task["project_id"] in self.shared_projects() and self._open(task["conversation_id"]))

    def _open(self, conversation_id: str | None) -> bool:
        return not conversation_id or self.db.scalar("SELECT visibility FROM conversations WHERE id=?", (conversation_id,)) != "private"

    def control_task(self, who: Principal, task: dict) -> bool:
        return who.owner or task["creator"] == who.key

    def conversation_filter(self, who: Principal, private: bool = True) -> tuple[str, list]:
        """SQL condition on `conversations c` for what may be retrieved. `private` is False when others can read the answer."""
        projects = self.shared_projects()
        shared = f"(c.visibility IN ('server','public') OR (c.visibility='project' AND c.project_id IN ({','.join('?' * len(projects)) or 'NULL'})))"
        if who.owner and private:
            return "(c.creator='owner' OR " + shared + ")", projects
        if who.owner:
            return shared, projects
        return "(c.creator=? OR " + shared + ")", [who.key, *projects]

    # Memory scopes: owner | member:<id> | project:<id> | server | public
    def memory_scopes(self, who: Principal, private: bool = True) -> list[str]:
        """Scopes that may be read. In a shared place the owner's private memory stays out of the answer."""
        shared = ["server", "public", *(f"project:{p}" for p in self.shared_projects())]
        if not who.owner:
            return [who.key, *shared]
        if not private:
            return shared
        return ["owner", *shared, *(f"project:{r['id']}" for r in self.db.all("SELECT id FROM projects WHERE visibility<>'shared' AND creator='owner'"))]

    def write_scope(self, who: Principal, private: bool = True, project: str | None = None, share: bool = False) -> str:
        """Members only ever write to their own scope, so they cannot plant memories for others."""
        if not who.owner:
            return who.key
        if share or not private:
            return f"project:{project}" if project else "server"
        return "owner"

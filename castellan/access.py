"""Who is asking, and what they may do. Every interface and every tool call goes through here.

Nothing in a prompt, a message or a configuration file can widen what `Access` allows: member limits are
intersected with fixed lists in schema.py, and the owner is recognised only by the configured Discord user ID,
a dashboard session or the local command line.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from .schema import MEMBER_GROUPS, MEMBER_PROVIDERS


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
    def discord(self, user_id: int, guild_id: int | None, name: str = "") -> Principal | None:
        """The principal behind a Discord user ID, or None when they must be ignored."""
        owner, home = int(self.cfg.get("access.owner_id") or 0), int(self.cfg.get("discord.guild_id") or 0)
        if guild_id is not None and (not home or int(guild_id) != home):
            return None  # another server, even when the owner writes there
        if owner and int(user_id) == owner:
            return OWNER
        if guild_id is None or not self.cfg.get("access.members_enabled"):
            return None
        return Principal("member", str(int(user_id)), name)

    def require_owner(self, who: Principal, what: str = "do this") -> None:
        if not who.owner:
            self.db.audit(who.key, "denied", what)
            raise Denied(f"Only the owner can {what}.")

    # Tools and providers
    def groups(self, who: Principal, wanted: list[str]) -> list[str]:
        if who.owner:
            return list(wanted)
        allowed = set(self.cfg.get("access.member_tools")) & set(MEMBER_GROUPS)
        return [g for g in wanted if g in allowed]

    def tool(self, who: Principal, tool) -> bool:
        return tool.name not in self.cfg.get("tools.disabled") and (who.owner or bool(self.groups(who, [tool.group])) and not tool.owner_only)

    def provider(self, who: Principal, name: str) -> str:
        """Why this person may not use a provider, or an empty string."""
        if who.owner or name == "local":
            return ""
        if name in ("claude", "chatgpt"):
            return f"the owner's {'Claude' if name == 'claude' else 'ChatGPT'} plan is for the owner only"
        return "" if name in set(self.cfg.get("access.member_providers")) & set(MEMBER_PROVIDERS) else "not enabled for server members"

    # Quotas
    def check_quota(self, who: Principal, background: bool = False) -> None:
        if who.owner:
            return
        midnight = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        used = self.db.scalar("SELECT COUNT(*) FROM tasks WHERE creator=? AND parent_id IS NULL AND created>=?", (who.key, midnight))
        if used >= self.cfg.get("access.member_daily_requests"):
            raise Denied("You have reached today's request limit.")
        if background:
            busy = self.db.scalar("SELECT COUNT(*) FROM tasks WHERE creator=? AND parent_id IS NULL AND kind<>'chat' AND state NOT IN "
                                  "('completed','failed','cancelled')", (who.key,))
            if busy >= self.cfg.get("access.member_max_tasks"):
                raise Denied(f"You already have {busy} unfinished tasks. Wait for one to end or cancel one.")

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

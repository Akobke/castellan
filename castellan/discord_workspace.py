"""Channels, threads and categories in the one configured Discord server. Implements the Surface interface."""
from __future__ import annotations

import contextlib
import re

import discord

from . import log
from .surface import Surface, SurfaceError

logger = log.get("discord")
# Everything the bot asks for, and why. Administrator is not needed.
PERMISSIONS = {
    "view_channel": "read the channels it works in", "send_messages": "answer", "send_messages_in_threads": "answer in threads",
    "read_message_history": "reply to messages and catch up after a disconnect", "embed_links": "status messages and reports", "attach_files": "return files",
    "add_reactions": "react to messages", "pin_messages": "pin messages", "create_public_threads": "task threads", "create_private_threads": "private threads for members",
    "manage_threads": "archive and reopen threads", "manage_channels": "create, move and archive channels",
}


def permissions() -> discord.Permissions:
    return discord.Permissions(**dict.fromkeys(PERMISSIONS, True))


def invite_url(application_id: int, guild_id: int = 0) -> str:
    extra = {"guild": discord.Object(guild_id), "disable_guild_select": True} if guild_id else {}
    return discord.utils.oauth_url(application_id, permissions=permissions(), scopes=("bot", "applications.commands"), **extra)


@contextlib.contextmanager
def explained(what: str):
    """Discord errors as one sentence."""
    try:
        yield
    except discord.Forbidden as exc:
        raise SurfaceError(f"Discord does not allow me to {what}. Check my role's permissions in the server and the channel.") from exc
    except discord.NotFound as exc:
        raise SurfaceError(f"I could not {what}: it no longer exists on Discord.") from exc
    except (discord.HTTPException, OSError) as exc:
        raise SurfaceError(f"I could not {what}: {str(exc)[:200]}") from exc


def digits(ref: str) -> int:
    found = re.search(r"\d{15,21}", str(ref))
    if not found:
        raise SurfaceError(f"'{ref}' is not a Discord ID")
    return int(found[0])


class DiscordWorkspace(Surface):
    name = "discord"
    client: discord.Client | None = None

    def guild(self) -> discord.Guild:
        ident = int(self.cfg.get("discord.guild_id") or 0)
        if not ident:
            raise SurfaceError("no server is configured; set discord.guild_id")
        if not self.connected():
            raise SurfaceError("Discord is not connected")
        guild = self.client.get_guild(ident)
        if not guild:
            raise SurfaceError("I am not a member of the configured server")
        return guild

    async def _channel(self, ref: str):
        """A channel or thread of the configured server. Anything else is refused, whoever asks."""
        guild, ident = self.guild(), digits(ref)
        channel = guild.get_channel_or_thread(ident)
        if channel is None:
            with explained("open that channel"):
                channel = await self.client.fetch_channel(ident)
        if getattr(getattr(channel, "guild", None), "id", None) != guild.id:
            raise SurfaceError("that channel is not in the configured server")
        return channel

    def _owner_only(self, guild: discord.Guild) -> dict:
        """Hide a channel from everyone but the owner and this bot. Set while creating, which needs no role permissions."""
        allow = discord.PermissionOverwrite(view_channel=True)
        return {guild.default_role: discord.PermissionOverwrite(view_channel=False), guild.me: allow,
                discord.Object(int(self.cfg.get("access.owner_id")), type=discord.Member): allow}

    async def _category(self, guild: discord.Guild, name: str, owner_only: bool = False) -> tuple[discord.CategoryChannel, bool]:
        found = next((c for c in guild.categories if c.name.casefold() == name.casefold()), None)
        if found:
            return found, False
        with explained(f"create the category {name}"):
            extra = {"overwrites": self._owner_only(guild)} if owner_only else {}
            return await guild.create_category(name[:100], reason="Castellan", **extra), True

    async def setup(self) -> str:
        guild, made, kept = self.guild(), [], 0
        missing = self.missing_permissions(guild)
        if missing:
            raise SurfaceError(f"I am missing these permissions in {guild.name}: {', '.join(missing)}")
        for section in self.cfg.get("workspace.layout"):
            hidden = section.get("access") == "owner"
            category, new = await self._category(guild, section["category"], hidden)
            made += [category.name] if new else []
            kept += not new
            for item in section.get("channels", []):
                if any(c.name.casefold() == item["name"].casefold() for c in guild.text_channels):
                    kept += 1
                    continue
                with explained(f"create #{item['name']}"):
                    extra = {"overwrites": self._owner_only(guild)} if item.get("access") == "owner" and not hidden else {}
                    await guild.create_text_channel(item["name"], category=category, topic=item.get("topic", ""), reason="Castellan", **extra)
                made.append("#" + item["name"])
        self.db.audit("owner", "workspace.setup", ", ".join(made) or "nothing to create")
        return (f"Created: {', '.join(made)}. " if made else "Nothing was missing. ") + f"{kept} already existed and were left alone."

    @staticmethod
    def missing_permissions(guild: discord.Guild) -> list[str]:
        have = guild.me.guild_permissions
        return [p.replace("_", " ") for p in PERMISSIONS if not getattr(have, p)]

    async def create_thread(self, channel_id: str, name: str, opening: str, member_id: str = "", private: bool = False) -> str:
        channel = await self._channel(channel_id)
        with explained("create a thread there"):
            if isinstance(channel, discord.ForumChannel):
                thread = (await channel.create_thread(name=name[:100], content=opening[:1950], reason="Castellan")).thread
            elif isinstance(channel, discord.TextChannel):
                kind = discord.ChannelType.private_thread if private else discord.ChannelType.public_thread
                thread = await channel.create_thread(name=name[:100], type=kind, reason="Castellan", **({"invitable": False} if private else {}))
                await thread.send(opening[:1950])
            else:
                raise SurfaceError("threads can only be started in text channels and forums")
        try:
            await thread.add_user(discord.Object(int(member_id or self.cfg.get("access.owner_id"))))
        except discord.HTTPException as exc:
            if private:  # nobody could see it
                with contextlib.suppress(discord.HTTPException):
                    await thread.delete()
                raise SurfaceError("I could not add you to the private thread") from exc
        return str(thread.id)

    async def create_channel(self, name: str, category: str, topic: str = "", owner_only: bool = False) -> str:
        guild = self.guild()
        wanted = name.casefold()
        if any(c.name.casefold() == wanted for c in guild.text_channels):
            raise SurfaceError(f"a channel named #{name} already exists")
        parent = (await self._category(guild, category))[0] if category else None
        with explained(f"create #{name}"):
            extra = {"overwrites": self._owner_only(guild)} if owner_only else {}
            made = await guild.create_text_channel(name[:100], category=parent, topic=topic[:1000], reason="Castellan", **extra)
        return str(made.id)

    async def manage(self, action: str, channel_id: str, message_id: str = "", text: str = "") -> str:
        guild = self.guild()
        if action == "create_category":
            category, new = await self._category(guild, text)
            return f"{'Created' if new else 'Already there:'} category {category.name}"
        channel = await self._channel(channel_id)
        thread, place = isinstance(channel, discord.Thread), f"<#{channel.id}>"
        with explained(f"{action.replace('_', ' ')} in {channel}"):
            if action == "rename":
                await channel.edit(name=text[:100])
            elif action == "topic":
                if thread:
                    raise SurfaceError("threads have no topic")
                await channel.edit(topic=text[:1000])
            elif action == "move" or (action in ("archive", "reopen") and not thread):
                if thread:
                    raise SurfaceError("threads cannot be moved")
                name = text if action == "move" else self.cfg.get(f"workspace.{'archive' if action == 'archive' else 'projects'}_category")
                await channel.edit(category=(await self._category(guild, name))[0])
            elif action in ("archive", "reopen"):
                await channel.edit(archived=action == "archive")
            elif action == "delete":
                self.db.audit("agent", "channel.deleted", f"{channel.id} {channel.name}")
                await channel.delete()
                return f"Deleted {channel.name}. Its record is kept."
            elif action == "post":
                await channel.send(text[:2000])
            else:
                message = await channel.fetch_message(digits(message_id))
                if action in ("edit", "delete_message") and message.author.id != self.client.user.id:
                    raise SurfaceError("I only edit and delete my own messages")
                await {"edit": lambda: message.edit(content=text[:2000]), "delete_message": message.delete, "pin": message.pin,
                       "react": lambda: message.add_reaction(text.strip())}[action]()
        return f"Done: {action.replace('_', ' ')} {place}"

    async def structure(self) -> str:
        guild, out = self.guild(), []
        for category, channels in guild.by_category():
            out.append(f"{category.name if category else 'No category'} ({category.id if category else '-'})")
            for channel in channels:
                out.append(f"  #{channel.name} ({channel.id})")
                out += [f"    thread {t.name} ({t.id})" for t in getattr(channel, "threads", []) if not t.archived]
        return "\n".join(out)

    def link(self, conversation: dict) -> str:
        if conversation["channel"] != "discord":
            return ""
        return f"https://discord.com/channels/{conversation['guild_id'] or '@me'}/{conversation['external_id'].partition(':')[0]}"

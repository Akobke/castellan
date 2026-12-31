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
    "add_reactions": "react to messages", "pin_messages": "pin messages", "create_public_threads": "task threads", "create_private_threads": "private threads",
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
    name, label = "discord", "Discord"
    can = frozenset({"channels", "threads"})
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
        """Hide a channel from everyone but the owner's accounts and this bot. Set while creating, which needs no role permissions."""
        allow = discord.PermissionOverwrite(view_channel=True)
        return {guild.default_role: discord.PermissionOverwrite(view_channel=False), guild.me: allow,
                **{discord.Object(ident, type=discord.Member): allow for ident in self.app.access.accounts()}}

    def for_the_owner(self, channel) -> bool:
        """May the owner's own work be shown here?"""
        return bool(self.cfg.get("discord.private_server")) or not channel.permissions_for(channel.guild.default_role).view_channel

    async def standard_channel(self, name: str):
        """A text channel by name. One that Castellan needs is created the first time; if you delete it later, it stays deleted."""
        guild = self.guild()
        if found := next((c for c in guild.text_channels if c.name == name), None):
            return found
        section, item = next(((s, i) for s in self.cfg.get("workspace.layout") for i in s.get("channels", []) if i["name"] == name), ({}, {}))
        if not item and name != self.cfg.get("workspace.thinking_channel"):
            raise SurfaceError(f"there is no channel #{name}. Known: {', '.join('#' + c.name for c in guild.text_channels)}")
        made = self.db.setting("workspace.created", [])
        if name in made:
            raise SurfaceError(f"#{name} was deleted. /setup creates it again")
        hidden = section.get("access", "owner" if not item else "") == "owner"
        category, _ = await self._category(guild, section.get("category", "AGENTS"), hidden)
        with explained(f"create #{name}"):
            extra = {"overwrites": self._owner_only(guild)} if hidden or item.get("access") == "owner" else {}
            channel = await guild.create_text_channel(name, category=category, topic=item.get("topic", ""), reason="Castellan", **extra)
        self.db.set_setting("workspace.created", [*made, name])
        return channel

    async def note(self, name: str, text: str, topic: str = "", thread: str = "") -> tuple[str, str]:
        from .discord_bot import split

        channel, place = await self.standard_channel(name), None
        if thread:
            try:
                place = await self._channel(thread)
            except SurfaceError:
                thread = ""  # it was deleted; start the topic again
        parts = split(text)
        if topic and not thread:
            return str(channel.id), await self.create_thread(str(channel.id), topic, text)
        for part in parts:
            with explained(f"write in #{name}"):
                await (place or channel).send(part)
        return str(channel.id), thread

    async def let_accounts_in(self) -> None:
        """Show the hidden channels to accounts that were added later, and say what is in the way."""
        guild, missing = self.guild(), []
        for ident in self.app.access.accounts():
            try:
                member = await guild.fetch_member(ident)
            except discord.NotFound:
                continue  # not in the server; direct messages work all the same
            if member.guild_permissions.administrator:
                continue
            for place in [*guild.categories, *guild.text_channels]:
                if place.permissions_for(member).view_channel or not place.permissions_for(guild.me).view_channel:
                    continue
                try:
                    await place.set_permissions(member, view_channel=True, reason="Castellan: one of the owner's accounts")
                except discord.HTTPException:
                    missing.append((ident, place.name))
        if missing:
            who = ", ".join(f"<@{i}>" for i in dict.fromkeys(i for i, _ in missing))
            self.app.alert_once(f"discord.accounts:{who}", f"{who} cannot see these channels: {', '.join(dict.fromkeys(n for _, n in missing))}. "
                                "Give that account a role with Administrator in the server settings, or give my role Manage Roles and restart me.", 7 * 86400)

    async def check_company(self) -> None:
        """Channels count as private, so say it when somebody else may be reading them."""
        if not self.cfg.get("discord.private_server"):
            return
        guild, mine = self.guild(), 0
        for ident in self.app.access.accounts():
            with contextlib.suppress(discord.NotFound):
                await guild.fetch_member(ident)
                mine += 1
        others = (guild.member_count or 0) - mine - 1
        if others != self.db.setting("discord.others", 0):
            self.db.set_setting("discord.others", others)
            if others > 0:
                self.app.notify(f"Besides your accounts and me, {others} other {'account is' if others == 1 else 'accounts are'} in {guild.name}. Other bots count too. "
                                "I use your private memory in its channels, so remove people who should not read that, or turn off `discord.private_server`.",
                                title="Who else is in the server", severity="high")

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

    async def create_thread(self, channel_id: str, name: str, opening: str, private: bool = False) -> str:
        from .discord_bot import split

        channel, (opening, *rest) = await self._channel(channel_id), split(opening)
        with explained("create a thread there"):
            if isinstance(channel, discord.ForumChannel):
                thread = (await channel.create_thread(name=name[:100], content=opening, reason="Castellan")).thread
            elif isinstance(channel, discord.TextChannel):
                kind = discord.ChannelType.private_thread if private else discord.ChannelType.public_thread
                thread = await channel.create_thread(name=name[:100], type=kind, reason="Castellan", **({"invitable": False} if private else {}))
                await thread.send(opening)
            else:
                raise SurfaceError("threads can only be started in text channels and forums")
            for part in rest:
                await thread.send(part)
        added = 0
        for ident in self.app.access.accounts():
            with contextlib.suppress(discord.HTTPException):
                await thread.add_user(discord.Object(ident))
                added += 1
        if private and not added:  # nobody could see it
            with contextlib.suppress(discord.HTTPException):
                await thread.delete()
            raise SurfaceError("I could not add you to the private thread")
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

    def server_id(self) -> str:
        return str(self.cfg.get("discord.guild_id"))

    def link(self, conversation: dict) -> str:
        if conversation["channel"] != self.name:
            return ""
        return f"https://discord.com/channels/{conversation['guild_id'] or '@me'}/{conversation['external_id'].partition(':')[0]}"

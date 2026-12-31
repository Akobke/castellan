"""Tools for conversations, projects, files, the chat workspace and settings, plus the actions behind them."""
from __future__ import annotations

import asyncio
import io
import json
import re
import time
import zipfile
from pathlib import Path

from .. import log
from ..access import Principal
from ..conversations import slugify, when
from ..providers.base import ProviderError
from ..schema import SETTINGS, problem_with
from ..surface import SurfaceError
from .registry import Registry, RunContext, ToolResult, params, safe_name

# Settings the agent may not change for anyone. The owner edits them in the files or the dashboard.
PROTECTED = ("access.", "approvals.", "anthropic.", "overrides.", "self_update.", "dashboard.", "discord.guild_id", "discord.enabled", "telegram.enabled",
             "claude.allow_usage_credits", "claude.command", "openrouter.enabled", "openrouter.daily_limit_usd", "openrouter.monthly_limit_usd",
             "openrouter.allowed_models", "openrouter.url", "ollama.url", "discord.private_server", "mcp.", "learning.approval", "servers.")


# Not even by a request: a wrong click would lock the owner out or could cost money.
NEVER_API = "Anthropic API billing has its own confirmation: /provider-enable-api or castellan api-billing."
NEVER = {"access.owner_id": "Run castellan set-owner on the main machine.", "access.telegram_id": "Run castellan telegram-pair on the main machine.", "approvals.required": "Change it in the dashboard."}


def member_folder(app, who: Principal) -> Path:
    path = app.cfg.dir("members") / (who.id if who.id.isdigit() else "unknown")
    path.mkdir(exist_ok=True)
    return path


def find_file(ctx: RunContext, ref: str) -> Path:
    """A file by artifact ID or path. Members reach only their own folder and files from conversations they can see."""
    app, who = ctx.app, ctx.who
    row = app.db.one("SELECT * FROM artifacts WHERE id=?", (ref,))
    if row:
        conv = app.conversations.load(row["conversation_id"])
        if who.owner or row["creator"] == who.key or (conv and app.access.see_conversation(who, conv)):
            return Path(row["path"])
        raise ValueError(f"no file {ref}")
    if who.owner:
        path = Path(ref).expanduser()
        return path if path.is_absolute() else app.cfg.workspace / path
    base = member_folder(app, who).resolve()
    path = (base / ref).resolve()
    if not path.is_relative_to(base):
        raise ValueError(f"no file {ref}")
    return path


def document_text(path: Path) -> str:
    """Readable text from text files, PDF and Word documents. Nothing in the file is executed."""
    data = path.read_bytes()
    if data[:5] == b"%PDF-":
        from pypdf import PdfReader

        return "\n\n".join(f"[page {i}]\n{page.extract_text() or ''}" for i, page in enumerate(PdfReader(io.BytesIO(data)).pages[:300], 1))
    if data[:2] == b"PK" and path.suffix.lower() == ".docx":
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > 50_000_000:
                raise ValueError("the document is too large when unpacked")
            xml = archive.read(info).decode("utf-8", "replace")
        text = re.sub(r"<w:tab/>", "\t", re.sub(r"</w:p>|<w:br/>", "\n", xml))
        from html import unescape

        return unescape(re.sub(r"<[^>]+>", "", text))
    if b"\0" in data[:4000]:
        raise ValueError(f"{path.name} is not a text, PDF or Word document")
    return data.decode("utf-8", "replace")


# Lifecycle actions, shared by tools, commands and approvals
async def archive_conversation(app, ident: str, actor: str) -> str:
    conv = app.conversations.get(ident)
    try:
        conv = await app.conversations.summarize(conv)
    except ProviderError:
        pass  # the plain record is current, a summary can follow later
    app.conversations.set_status(conv, "archived", actor)
    if app.surfaces.owns(conv) and conv["kind"] in ("thread", "channel") and ":" not in conv["external_id"]:
        try:
            await app.surfaces.of(conv).manage("archive", conv["external_id"])
        except SurfaceError as exc:
            return f"The record of \"{conv['title']}\" is archived. The channel was left as it is: {exc}"
    return f"Archived \"{conv['title'] or 'the conversation'}\". Its record and messages are kept."


async def archive_project(app, ident: str, actor: str) -> str:
    from ..access import OWNER

    project = app.projects.get(ident)
    for row in app.db.all("SELECT id FROM conversations WHERE project_id=? AND status='active' AND kind IN ('thread','channel')", (ident,)):
        await archive_conversation(app, row["id"], actor)
    try:
        project = await app.projects.summarize(app.projects.get(ident))
    except ProviderError:
        pass
    app.projects.update(project, OWNER, status="archived")
    return f"Archived the project {project['name']} and its conversations. All records and files are kept."


async def delete_place(app, conv: dict, actor: str, who: Principal) -> str:
    """Delete a Discord channel or thread. The record is completed first and never deleted."""
    app.access.require_owner(who, "delete channels")
    channel = conv["external_id"].partition(":")[0]
    try:
        conv = await app.conversations.summarize(conv)
    except ProviderError:
        app.conversations.write(conv)
    if app.approvals.needed("delete_channel"):
        app.approvals.request("delete_channel", f"Delete {conv['title'] or 'a channel'}", f"This deletes the {app.surfaces.of(conv).label} {conv['kind']} <#{channel}> and its messages there. "
                              "The conversation record, history, tasks and files stay with me.", {"channel_id": channel}, actor)
        return "The record is up to date. I asked the owner to confirm the deletion."
    return await app.surfaces.of(conv).manage("delete", channel)


async def tidy(app) -> int:
    """Archive the threads of tasks that ended a while ago."""
    hours = app.cfg.get("conversations.archive_task_threads_hours")
    if not hours or not app.surfaces.channels().connected():
        return 0
    rows = app.db.all(
        "SELECT c.id FROM conversations c WHERE c.kind='thread' AND c.status='active' AND c.updated<? AND EXISTS(SELECT 1 FROM tasks t WHERE t.conversation_id=c.id "
        "AND t.kind<>'chat') AND NOT EXISTS(SELECT 1 FROM tasks t WHERE t.conversation_id=c.id AND t.state NOT IN ('completed','failed','cancelled')) LIMIT 5",
        (time.time() - hours * 3600,))
    for row in rows:
        await archive_conversation(app, row["id"], "maintenance")
    return len(rows)


async def continue_in_thread(app, who: Principal, conv: dict, title: str, opening: str, channel_id: str = "", private: bool = False) -> dict:
    """Move a discussion into a new thread. Only `opening` is posted; a private history is not copied."""
    surface = app.surfaces.channels()
    channel = channel_id or (conv["external_id"].partition(":")[0] if conv["channel"] == surface.name and conv["kind"] == "channel" else "")
    if conv["kind"] == "thread" and not channel_id:
        raise ValueError("this is already a thread; name a channel to continue somewhere else")
    if not channel:
        raise ValueError("name the server channel (its ID) in which the thread should start")
    if channel_id and not who.owner:
        raise ValueError("only the owner can choose another channel")
    name = app.channel_name("conversation", title)
    ident = await surface.create_thread(channel, name, opening, private=private)
    visibility = "private" if private or (conv["visibility"] == "private" and not who.owner) else "server" if conv["visibility"] == "private" else conv["visibility"]
    new = app.conversations.open(surface.name, ident, title[:120], "thread", who.key, visibility, conv["guild_id"] or surface.server_id(), channel,
                                 conv["project_id"] if visibility != "server" else None, opening[:500])
    app.conversations.message(new, "assistant", opening, "agent")
    app.conversations.write(app.conversations.relate(conv, new["id"]))  # noted on the older, possibly private side only
    return new


async def create_place(app, who: Principal, name: str, kind: str = "channel", topic: str = "", purpose: str = "", shared: bool = True, category: str = "") -> tuple[dict, dict | None]:
    """A new channel, for a project together with its record."""
    app.access.require_owner(who, "create channels")
    project = None
    if kind == "project":
        existing = app.db.one("SELECT id FROM projects WHERE slug=? AND status='active'", (slugify(name),))
        project = app.projects.get(existing["id"]) if existing else app.projects.create(name, who, purpose, shared)
        category = category or app.cfg.get("workspace.projects_category")
        placed = app.db.one("SELECT * FROM conversations WHERE project_id=? AND kind='channel' AND status='active' AND external_id NOT LIKE '%:%'", (project["id"],))
        if placed:
            raise ValueError(f"the project {project['name']} already has the channel <#{placed['external_id']}>")
    title = app.channel_name({"project": "project", "research": "research", "ops": "ops"}.get(kind, "conversation"), name)
    surface = app.surfaces.channels()
    ident = await surface.create_channel(title, category, topic or purpose[:200], owner_only=not shared)
    conv = app.conversations.open(surface.name, ident, name[:120], "channel", who.key, "project" if project and shared else "server" if shared else "private",
                                  surface.server_id(), "", project["id"] if project else None, purpose[:500])
    if project:
        app.projects.write(project)
    return conv, project


def register(reg: Registry) -> None:
    STR_LIST = {"type": "array", "items": {"type": "string"}}

    def here(ctx: RunContext) -> dict:
        ident = ctx.task["conversation_id"] or ctx.app.orchestrator.get(ctx.task["root_id"])["conversation_id"]
        if not ident:
            raise ValueError("this work does not belong to a conversation")
        return ctx.app.conversations.get(ident)

    def pick(ctx: RunContext, ident: str) -> dict:
        if not ident:
            return here(ctx)
        conv = ctx.app.conversations.allowed(ctx.who, ident)
        if not ctx.private and conv["visibility"] == "private" and conv["id"] != here(ctx)["id"]:
            raise ValueError("that conversation is private and other people can read this one; ask again in a direct message")
        return conv

    def mine(ctx: RunContext, conv: dict) -> dict:
        if not ctx.who.owner and conv["creator"] != ctx.who.key:
            raise ValueError("only the owner or the person who started this conversation can change it")
        return conv

    # Files
    @reg.tool("read_document", "files", "Read an attached or saved file as text: plain text, code, configuration, PDF or Word. Takes a file id or a path.",
              params(["file"], file="File id or path", offset={"type": "integer", "description": "Start at this character"}))
    async def read_document(ctx, file, offset=0):
        path = find_file(ctx, file)
        if not path.is_file():
            return ToolResult(f"No file {file}", ok=False)
        if path.stat().st_size > ctx.app.cfg.get("discord.max_attachment_mb") * 1048576:
            return ToolResult("The file is larger than discord.max_attachment_mb", ok=False)
        text = await asyncio.to_thread(document_text, path)
        part = text[max(offset, 0):max(offset, 0) + 40000]
        more = f"\n[{len(text)} characters in total; continue with offset={offset + 40000}]" if len(text) > offset + 40000 else ""
        return ToolResult(part + more, source=f"file {path.name}")

    @reg.tool("save_file", "files", "Save text as a file and keep it with the project or conversation. Use send_file to deliver it.",
              params(["name", "content"], name="File name", content="Full content", project="Project ID or name (optional)"))
    async def save_file(ctx, name, content, project=""):
        app = ctx.app
        if len(content) > 2_000_000:
            return ToolResult("Files are limited to 2 million characters", ok=False)
        found = app.projects.allowed(ctx.who, project, edit=True) if project else None
        folder = app.projects.folder(found) / "files" if found else member_folder(app, ctx.who) if not ctx.who.owner else app.cfg.dir("artifacts") / ctx.task["root_id"]
        folder.mkdir(parents=True, exist_ok=True)
        if not ctx.who.owner and len(list(folder.iterdir())) >= 200:
            return ToolResult("Your folder is full (200 files)", ok=False)
        path = folder / safe_name(name)
        await asyncio.to_thread(path.write_text, content)
        ident = app.add_artifact(path, app.orchestrator.get(ctx.task["root_id"]), project_id=found["id"] if found else None)
        return f"Saved {path.name}, file id {ident}" + (f", at {path}" if ctx.who.owner else "")

    @reg.tool("list_files", "files", "List saved files of a project, or this person's own files.", params(project="Project ID or name (optional)"))
    async def list_files(ctx, project=""):
        app = ctx.app
        if project:
            found = app.projects.allowed(ctx.who, project)
            rows = app.db.all("SELECT * FROM artifacts WHERE project_id=? ORDER BY created DESC LIMIT 100", (found["id"],))
        else:
            rows = app.db.all("SELECT * FROM artifacts WHERE creator=? ORDER BY created DESC LIMIT 50", (ctx.who.key,))
        return "\n".join(f"{r['id']} {r['name']} ({r['mime']}, {when(r['created'])})" for r in rows) or "No files"

    # Conversations and decisions
    @reg.tool("find_conversations", "conversations", "Find earlier conversations by topic, across everything this person may see.",
              params(["query"], query="Topic or words", limit={"type": "integer", "minimum": 1, "maximum": 20}))
    async def find_conversations(ctx, query, limit=6):
        found = await ctx.app.conversations.search(ctx.who, query, limit, ctx.private)
        text = "\n\n".join(f"[{c['id']}] {c['title'] or 'Untitled'} ({c['kind']}, {c['status']}, last active {when(c['updated'])}) {c['url']}\n{c['summary'][:400] or c['snippet']}" for c in found)
        return ToolResult(text, source="earlier conversations") if text else "No conversation matches"

    @reg.tool("read_conversation", "conversations", "Read a conversation's record (objective, summary, decisions, tasks) and its latest messages. Leave id out for this one.",
              params(id="Conversation ID", messages={"type": "integer", "minimum": 0, "maximum": 100, "description": "How many messages, default 20"}))
    async def read_conversation(ctx, id="", messages=20):
        conv = pick(ctx, id)
        rows = ctx.app.db.all("SELECT * FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT ?", (conv["id"], messages))[::-1]
        talk = "\n\n".join(f"[{when(r['created'])} {r['author_name'] or r['author']}] {r['content'][:3000]}" for r in rows)
        return ToolResult(f"{ctx.app.conversations.render(conv)}\n## Latest messages\n\n{talk}", source=f"conversation {conv['id']}")

    @reg.tool("summarize_conversation", "conversations", "Bring a conversation's record up to date and return it. Leave id out for this one.", params(id="Conversation ID"))
    async def summarize_conversation(ctx, id=""):
        conv = await ctx.app.conversations.summarize(pick(ctx, id))
        return ToolResult(ctx.app.conversations.render(conv), source=f"conversation {conv['id']}")

    @reg.tool("update_conversation", "conversations", "Change this conversation: its title, objective, who may see it later (private, project, server), or how much progress to "
              "report here (off, important, normal, detailed).",
              params(title="Title", objective="Current objective", visibility={"type": "string", "enum": ["private", "project", "server"]},
                     progress={"type": "string", "enum": ["off", "important", "normal", "detailed"]}))
    async def update_conversation(ctx, title="", objective="", visibility="", progress=""):
        app, conv = ctx.app, mine(ctx, here(ctx))
        if values := {k: v for k, v in (("title", title[:120]), ("objective", objective[:500])) if v}:
            app.conversations.update(conv, **values)
            app.conversations.event(conv, "updated", **values)
        if visibility:
            if ctx.tainted:
                return ToolResult("Visibility cannot be changed after reading outside content. The person can use /conversation.", ok=False)
            app.conversations.share(ctx.who, conv, visibility)
        if progress:
            app.overrides.set(f"conversation:{conv['id']}", "notifications.progress", progress, ctx.who.key)
        return "Updated"

    @reg.tool("record_decision", "conversations", "Record a decision that was made, with its reason, in the decision log.",
              params(["decision"], decision="What was decided", reason="Why", project="Project ID or name"), once=True)
    async def record_decision(ctx, decision, reason="", project=""):
        found = ctx.app.projects.allowed(ctx.who, project, edit=True)["id"] if project else None
        return f"Decision {ctx.app.conversations.decide(decision, here(ctx), ctx.who.key, reason, found)} recorded"

    @reg.tool("find_decisions", "conversations", "Look up recorded decisions.", params(query="Words to find", project="Project ID or name"))
    async def find_decisions(ctx, query="", project=""):
        found = ctx.app.projects.allowed(ctx.who, project)["id"] if project else ""
        rows = ctx.app.conversations.decisions(ctx.who, ctx.private, found, query)
        return "\n".join(f"{when(d['created'])[:10]} {d['content']}{' because ' + d['reason'] if d['reason'] else ''} (in {d['conversation'] or d['conversation_id']})" for d in rows) or "No decisions found"

    @reg.tool("note", "conversations", "Write something down in the owner's Discord server, where both of you can find it again. channel: notes (findings, how-tos, facts about a "
              "system), research (results with their sources), ideas (suggestions, things to try) or another text channel by name. Give a `topic`: everything on one topic is collected in "
              "one thread, so use the topic's earlier wording. The text must stand alone. No credentials.",
              params(["text"], text="The note, in Markdown", channel="Channel name, default notes", topic="Short topic, e.g. Backup server"), owner_only=True, once=True)
    async def note(ctx, text, channel="notes", topic=""):
        app, name, topic = ctx.app, channel.strip().lstrip("#").lower(), topic.strip()[:90]
        if not text.strip():
            return ToolResult("The note is empty", ok=False)
        if name in (*app.cfg.get("workspace.live_pages"), app.cfg.get("workspace.thinking_channel")):
            return ToolResult(f"#{name} is filled automatically. Choose another channel.", ok=False)
        surface = app.surfaces.channels()
        known = app.db.one("SELECT external_id FROM conversations WHERE channel=? AND kind='thread' AND status<>'removed' AND lower(title)=lower(?) AND objective=?",
                           (surface.name, topic, f"Notes in #{name}")) if topic else None
        place, thread = await surface.note(name, log.redact(text), topic, known["external_id"] if known else "")
        guild = surface.server_id()
        if thread:
            conv = app.conversations.open(surface.name, thread, topic, "thread", guild_id=guild, parent_channel=place, objective=f"Notes in #{name}")
        else:
            conv = app.conversations.open(surface.name, place if app.conversations.find(surface.name, place) else f"{place}:owner", f"#{name}", "channel", guild_id=guild)
        app.conversations.message(conv, "assistant", text, "agent", task_id=ctx.task["root_id"])
        return f"Written down in <#{thread or place}> ({surface.link(conv)})"

    @reg.tool("bookmark", "conversations", "Save a bookmark to this conversation, or list this person's bookmarks (leave note out).", params(note="What to remember", link="Optional URL"))
    async def bookmark(ctx, note="", link=""):
        if note:
            return f"Bookmark {ctx.app.conversations.bookmark(ctx.who, here(ctx), note, link)} saved"
        return "\n".join(f"{b['id']} {b['note']} {b['link']} ({b['conversation']}, {b['conversation_id']})" for b in ctx.app.conversations.bookmarks(ctx.who)) or "No bookmarks"

    @reg.tool("project", "conversations", "Work with projects. list; show (full overview, also good as a handoff); create; update; summarize (rebuild the state from conversations and tasks); "
              "add_conversation (put this conversation into the project).",
              params(["operation"], operation={"type": "string", "enum": ["list", "show", "create", "update", "summarize", "add_conversation"]}, project="Project ID or name",
                     purpose="What it is for", state="Where it stands", architecture="Design and structure", issues=STR_LIST, next_steps=STR_LIST,
                     shared={"type": "boolean", "description": "Others may see it"}))
    async def project(ctx, operation, project="", shared=None, **fields):
        app, who = ctx.app, ctx.who
        if operation == "list":
            return "\n".join(f"{p['id']} {p['name']} ({p['status']}, {p['visibility']}, {p['open_tasks']} open tasks): {p['state'][:150] or p['purpose'][:150]}"
                             for p in app.projects.listing(who, ctx.private)) or "No projects"
        if operation == "create":
            app.access.require_owner(who, "create projects")
            made = app.projects.create(project, who, fields.get("purpose", ""), bool(shared))
            return f"Created project {made['name']} ({made['id']})"
        found = app.projects.allowed(who, project, edit=operation in ("update", "summarize", "add_conversation"))
        if not ctx.private and found["visibility"] != "shared" and here(ctx)["project_id"] != found["id"]:
            return ToolResult("That project is private and other people can read this conversation.", ok=False)
        if operation == "show":
            return app.projects.render(found)
        if operation == "summarize":
            return app.projects.render(await app.projects.summarize(found))
        if operation == "add_conversation":
            app.projects.assign(found, mine(ctx, here(ctx)))
            return f"This conversation now belongs to {found['name']}"
        if shared is not None and ctx.tainted:
            return ToolResult("Sharing cannot be changed after reading outside content.", ok=False)
        app.projects.update(found, who, visibility=None if shared is None else "shared" if shared else "private", **fields)
        return "Updated"

    @reg.tool("activity", "conversations", "What was completed, failed, decided or is waiting in the last hours, across all of the owner's work.",
              params(hours={"type": "number", "minimum": 1, "maximum": 744}), owner_only=True)
    async def activity(ctx, hours=24):
        if not ctx.private:
            return ToolResult("This overview is private to the owner. Ask in a direct message.", ok=False)
        return ctx.app.notifier.digest(hours)

    # The chat workspace
    @reg.tool("continue_in_thread", "workspace", "Move this discussion into a new thread. `opening` is posted there and must stand alone: the objective, what is known, what is open. "
              "From a direct message, the owner names a server channel; include nothing private.",
              params(["title", "opening"], title="Thread title", opening="First message", channel_id="Channel ID (owner only)"), once=True)
    async def thread(ctx, title, opening, channel_id=""):
        new = await continue_in_thread(ctx.app, ctx.who, here(ctx), title, opening, channel_id)
        return f"Created <#{new['external_id']}> (conversation {new['id']})"

    @reg.tool("create_channel", "workspace", "Create a channel in the server. kind=project also creates the project record. Only for topics that will continue; otherwise use a thread.",
              params(["name"], name="Plain name, e.g. RadioTrack", kind={"type": "string", "enum": ["project", "research", "ops", "channel"]}, purpose="What it is for",
                     category="Category name", shared={"type": "boolean", "description": "False hides it from everyone but the owner (default true)"}), owner_only=True, once=True)
    async def create_channel(ctx, name, kind="project", purpose="", category="", shared=True):
        conv, made = await create_place(ctx.app, ctx.who, name, kind, purpose=purpose, shared=shared, category=category)
        return f"Created <#{conv['external_id']}> (conversation {conv['id']}{', project ' + made['id'] if made else ''})"

    @reg.tool("workspace_layout", "workspace", "Show the server's categories, channels and active threads with their IDs, or create missing standard channels (setup=true).",
              params(setup={"type": "boolean"}), owner_only=True)
    async def workspace_layout(ctx, setup=False):
        surface = ctx.app.surfaces.channels()
        return await (surface.setup() if setup else surface.structure())

    @reg.tool("manage_channel", "workspace", "Change a channel, thread or message. Actions: rename, topic, move (to a category), archive, reopen, delete, create_category, post, edit, "
              "delete_message, pin, react.",
              params(["action"], action={"type": "string", "enum": ["rename", "topic", "move", "archive", "reopen", "delete", "create_category", "post", "edit", "delete_message", "pin", "react"]},
                     channel_id="Channel or thread ID; leave out for this one", message_id="Message ID", text="New name, topic, category name, message text or emoji"), owner_only=True)
    async def manage_channel(ctx, action, channel_id="", message_id="", text=""):
        app, surface = ctx.app, ctx.app.surfaces.channels()
        if action == "create_category":
            return await surface.manage(action, "", text=text)
        if not channel_id:
            if here(ctx)["channel"] != surface.name:
                return ToolResult("This conversation is not in a channel. Name the channel or thread by its ID; workspace_layout lists them.", ok=False)
            channel_id = here(ctx)["external_id"].partition(":")[0]
        conv = app.conversations.find(surface.name, channel_id)
        app.db.audit(f"agent:{ctx.agent}", f"channel.{action}", f"[{ctx.task_id}] {channel_id} {text[:200]}")
        if action == "archive" and conv:
            if app.approvals.needed("archive_conversation"):
                app.approvals.request("archive_conversation", f"Archive {conv['title']}", "The channel is archived. All records stay.", {"conversation": conv["id"]}, f"agent:{ctx.agent}")
                return "I asked the owner to confirm."
            return await archive_conversation(app, conv["id"], f"agent:{ctx.agent}")
        if action == "delete":
            conv = conv or {"id": "", "external_id": channel_id, "title": f"channel {channel_id}", "kind": "channel"}
            if not conv["id"]:
                conv = app.conversations.open(surface.name, channel_id, kind="channel", creator="owner")
            return await delete_place(app, conv, f"agent:{ctx.agent}", ctx.who)
        if action == "reopen" and conv:
            app.conversations.set_status(conv, "active", ctx.who.key)
        return await surface.manage(action, channel_id, message_id=message_id, text=text)

    @reg.tool("archive_project", "workspace", "Archive a project with its channels and threads. Everything is kept and can be reopened.", params(["project"], project="Project ID or name"), owner_only=True)
    async def archive(ctx, project):
        app, found = ctx.app, ctx.app.projects.allowed(ctx.who, project, edit=True)
        if app.approvals.needed("archive_project"):
            app.approvals.request("archive_project", f"Archive the project {found['name']}", "Its channels move to the archive and its threads are closed. All records stay.",
                                  {"project": found["id"]}, f"agent:{ctx.agent}")
            return "I asked the owner to confirm."
        return await archive_project(app, found["id"], f"agent:{ctx.agent}")

    # Settings
    @reg.tool("explain_setting", "conversations", "Explain which value of a setting applies here and why. For the model in use, leave path out.", params(path="Setting such as routing.default"))
    async def explain_setting(ctx, path="routing.default"):
        if not ctx.who.owner and path != "routing.default":
            return ToolResult("Settings are visible to the owner only.", ok=False)
        if path not in SETTINGS:
            return ToolResult(f"There is no setting {path}", ok=False)
        app = ctx.app
        chain = app.overrides.chain(path, app.orchestrator.get(ctx.task_id), ctx.agent)
        text = f"{path} = {json.dumps(chain[0]['value'])}, from {chain[0]['level']} ({chain[0]['note']})"
        if chain[1:]:
            text += "\nOverridden: " + "; ".join(f"{json.dumps(c['value'])} from {c['level']} ({c['note']})" for c in chain[1:])
        if path == "routing.default":
            text += "\nauto means the policy for the kind of work decides (providers/routing.yaml)."
            text += f"\nYou are running on {ctx.model}."
        return text

    @reg.tool("switch_model", "conversations", "Change the model for this conversation, a task, a project, or (owner only) everything. A choice for one scope never changes the others. "
              "Use `hours` for a temporary switch.",
              params(["model"], model="auto, claude/<model>, chatgpt/<model>, ollama/<model>, openrouter/<model> or anthropic/<model>",
                     scope={"type": "string", "enum": ["conversation", "task", "project", "global"]}, target="Task or project ID", hours={"type": "number", "minimum": 0.1, "maximum": 8760}))
    async def switch_model(ctx, model, scope="conversation", target="", hours=0):
        app = ctx.app
        if ctx.tainted:
            return ToolResult("The model cannot be switched after reading outside content. The person can use /model.", ok=False)
        if scope == "conversation":
            where = f"conversation:{mine(ctx, here(ctx))['id']}"
        elif scope == "task":
            where = f"task:{app.orchestrator.own(ctx.who, target, control=True)['id']}"
        elif scope == "project":
            where = f"project:{app.projects.allowed(ctx.who, target, edit=True)['id']}"
        else:
            where = "global"
        ref = app.set_model(model, ctx.who.key, ctx.who, where, hours * 3600 if hours else None)
        return f"{ref} is now used for {scope}{f' for {hours:g} hours' if hours else ''}"

    @reg.tool("settings", "settings", "Look up settings, or change one that the owner asked for in this conversation. Give no path to list them all. A null value returns to the default. "
              "A protected setting becomes a request that the owner approves with a button in Discord or in the dashboard.",
              params(path="section.key", value={"description": "New value; leave out to read"}), owner_only=True)
    async def settings(ctx, path="", **given):
        cfg = ctx.app.cfg
        rows = [d for d in cfg.describe() if path in d["path"]]
        if "value" not in given:
            if not ctx.private:
                return ToolResult("Settings are private to the owner. Ask in a direct message.", ok=False)
            return "\n".join(f"{d['path']} = {json.dumps(d['value'])} ({d['source']}): {d['help']}" for d in rows) or "No such setting"
        if ctx.task["kind"] != "chat" or ctx.tainted:
            return ToolResult("Settings can only be changed in a conversation with the owner that has not read outside content.", ok=False)
        exact = next((d for d in rows if d["path"] == path), None)
        if exact is None:
            return ToolResult(f"There is no setting {path}. Look it up first.", ok=False)
        if path in NEVER or path.startswith("anthropic."):
            return ToolResult(f"{path} cannot be changed from here. {NEVER.get(path, NEVER_API)}", ok=False)
        if path.startswith(PROTECTED):
            if given["value"] is not None and (problem := problem_with(SETTINGS[path], given["value"])):
                return ToolResult(f"{path}: {problem}", ok=False)
            now, new = exact["value"], given["value"]
            if path in ("mcp.servers", "servers.hosts"):  # only the servers that change, so that a new one cannot hide in a long list
                new = new or {}
                now, new = ({k: v for k, v in side.items() if now.get(k) != new.get(k)} for side in (now, new))
            shown = [json.dumps(v).replace("`", "\\u0060") for v in (now, new)]
            if sum(map(len, shown)) > 3000:
                return ToolResult("This change is too long to show in a request. Ask for it in smaller steps, or let the owner make it in the dashboard.", ok=False)
            asked = ctx.app.approvals.request("protected_setting", f"Change {path}", f"{exact['help']}\n\nNow: `{shown[0]}`\nNew: `{shown[1]}`"
                                              + (" (the default)" if given["value"] is None else ""), {"path": path, "value": given["value"]}, ctx.who.key)
            return ToolResult(f"{path} is protected, so nothing has changed yet. Request {asked['id']} waits for the owner's approval in Discord or in the dashboard.", ok=False)
        ctx.app.configure({path: given["value"]}, f"agent:{ctx.agent}")
        return f"{path} is now {json.dumps(cfg.get(path))}" + (". It is used after a restart." if exact["restart"] else "")


"""Slash commands. Every one goes through `Access` first; hiding owner commands from the menu is only for tidiness."""
from __future__ import annotations

import asyncio
import inspect
from pathlib import Path
from typing import Literal

import discord
from discord import app_commands

from .tools import workspace

Progress = Literal["off", "important", "normal", "detailed"]


def register(bot, tree: app_commands.CommandTree, guild: discord.Object | None = None) -> None:
    """Without a guild these are the owner's direct-message commands; with one, the server's."""
    app, run = bot.app, bot.commands

    async def gate(i: discord.Interaction) -> bool:
        who = app.access.discord(i.user.id, i.guild_id, i.user.display_name)
        if who is None:
            bot.refuse(i.user.id, f"command in {i.guild_id or 'direct message'}")
            await i.response.send_message("This agent is not available to you here.", ephemeral=True)
            return False
        i.extras["who"] = who
        if i.type is discord.InteractionType.application_command:
            app.db.audit(f"discord:{i.user.id}", "command", str(i.command and i.command.name))
        return True

    tree.interaction_check = gate

    def command(name: str, description: str, /, owner: bool = False, **options: str):
        """The function gets (who, conversation, actor, **options) and returns text or a file."""
        def add(fn):
            async def callback(i: discord.Interaction, **given):
                who = i.extras["who"]
                await i.response.defer(ephemeral=i.guild is not None)  # only the person who asked sees the answer
                try:
                    if owner:
                        app.access.require_owner(who, f"use /{name}")
                    out = fn(who, bot.place(i.channel, who), f"discord:{i.user.id}", **given)
                    out = await out if asyncio.iscoroutine(out) else out
                except (ValueError, KeyError) as exc:
                    out = f"⚠️ {exc}"
                if isinstance(out, Path):
                    await i.followup.send(file=discord.File(out), ephemeral=i.guild is not None)
                    return
                from .discord_bot import buttons_view, split

                if isinstance(out, dict):
                    await i.followup.send(out["text"], view=buttons_view(out["buttons"]), ephemeral=i.guild is not None)
                    return

                for part in split(str(out))[:5]:
                    await i.followup.send(part, ephemeral=i.guild is not None)

            wanted = list(inspect.signature(fn, eval_str=True).parameters.values())[3:]
            wanted = [p for p in wanted if not p.name.startswith("_")]
            first = inspect.Parameter("i", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=discord.Interaction)
            callback.__signature__ = inspect.Signature([first, *(p.replace(kind=inspect.Parameter.POSITIONAL_OR_KEYWORD) for p in wanted)])
            callback.__annotations__ = {"i": discord.Interaction, **{p.name: p.annotation for p in wanted}}
            callback.__name__ = name.replace("-", "_")
            if options:
                callback = app_commands.describe(**options)(callback)
            made = app_commands.Command(name=name, description=description, callback=callback)
            if guild is None:
                made.allowed_contexts = app_commands.AppCommandContext(guild=False, dm_channel=True, private_channel=False)
            elif owner:
                made.default_permissions = discord.Permissions(manage_guild=True)
            tree.add_command(made, guild=guild)
            return fn
        return add

    # Work
    @command("help", "What I can do")
    def help_(who, conv, actor):
        return run.help(who)

    @command("status", "Health and load")
    def status(who, conv, actor):
        return run.status(who)

    @command("task", "Start a background task, inspect one, or answer its question", objective="Start a task with this objective", id="Task to inspect or answer",
             answer="Your answer to the task's question", agent="Agent for the new task", model="Model for the new task only")
    async def task(who, conv, actor, objective: str = "", id: str = "", answer: str = "", agent: str = "", model: str = ""):
        if id and answer:
            return run.answer(who, id, answer, actor)
        if id:
            return run.task(who, id)
        if not objective:
            raise ValueError("give an objective or a task id")
        if model:
            model = app.model_ref(model)
            if model != "auto" and (refused := app.access.provider(who, model.partition("/")[0])):
                raise ValueError(refused)
        made = await app.start_task(who, objective, conv, role=agent or "general", model="" if model == "auto" else model)
        place = app.conversations.get(made["conversation_id"])
        where = f" in <#{place['external_id']}>" if place["id"] != conv["id"] else " here"
        return f"Started `{made['id']}`. I report progress and the result{where}."

    @command("tasks", "Recent tasks", state="Only this state")
    def tasks(who, conv, actor, state: Literal["pending", "running", "waiting", "completed", "failed", "cancelled"] | None = None):
        return run.tasks(who, state or "")

    @command("task-list", "The task board: backlog, planned, in progress, blocked, completed, failed")
    def board(who, conv, actor):
        return run.board("" if who.owner else who.key)

    for action, text in (("cancel", "Cancel a task"), ("pause", "Pause a task; its progress is kept"), ("resume", "Resume a paused, waiting, failed or cancelled task")):
        @command(f"task-{action}", text, id="Task id")
        def control(who, conv, actor, id: str, _action=action):
            return run.control(who, _action, id, actor)

    @command("task-priority", "Change a task's priority", owner=True, id="Task id", priority="2 runs first, 9 last")
    def priority(who, conv, actor, id: str, priority: app_commands.Range[int, 2, 9]):
        return run.priority(who, id, priority, actor)

    @command("queue", "Work that is waiting or running, in order")
    def queue(who, conv, actor):
        return run.queue(who)

    # Conversations
    @command("conversation", "This conversation's record, sharing and progress updates", visibility="Who may find it later", progress="Progress updates in this place",
             project="Put it into this project")
    def conversation(who, conv, actor, visibility: Literal["private", "project", "server"] | None = None, progress: Progress | None = None, project: str = ""):
        return run.conversation(who, conv, visibility or "", progress or "", project)

    @command("conversations", "Recent conversations", status="active or archived")
    def conversations(who, conv, actor, status: Literal["active", "archived"] | None = None):
        return run.conversations(who, True, status or "")

    @command("recall", "Find earlier conversations and memories", query="Topic or words")
    def recall(who, conv, actor, query: str):
        return run.recall(who, True, query)

    @command("summarize", "Summarize this conversation or another one", id="Conversation id")
    def summarize(who, conv, actor, id: str = ""):
        return run.summarize(who, True, conv, id)

    @command("new-thread", "Continue this conversation in a new thread", title="Title", opening="First message; leave out to post the objective",
             channel="Channel to start it in (owner)", private="Only you can see it")
    async def new_thread(who, conv, actor, title: str, opening: str = "", channel: str = "", private: bool = False):
        if not opening:
            opening = f"**{title}**" + (f"\n{conv['objective']}" if conv["objective"] and conv["kind"] != "dm" else "")
        made = await workspace.continue_in_thread(app, who, conv, title, opening, channel, private)
        return f"Continue in <#{made['external_id']}>."

    @command("archive", "Archive this conversation; its record stays")
    def archive(who, conv, actor):
        return run.archive(who, conv, actor)

    @command("export", "Export this conversation or a project", project="Project id or name", format="File format")
    def export(who, conv, actor, project: str = "", format: Literal["md", "json"] = "md"):
        return run.export(who, True, conv, project, format)

    @command("bookmark", "Bookmark something here, or list your bookmarks", note="What to remember", link="Message or web link")
    def bookmark(who, conv, actor, note: str = "", link: str = ""):
        return run.bookmark(who, conv, note, link)

    @command("new", "Start over here; records and long-term memory stay")
    def new(who, conv, actor):
        if not who.owner and conv["creator"] != who.key:
            raise ValueError("only the person who started this conversation can reset it")
        app.reset_conversation(conv)
        return "Fresh start."

    @command("projects", "Projects you can see")
    def projects(who, conv, actor):
        return run.projects(who, True)

    @command("project", "A project's overview, ready to hand off", name="Project id or name", refresh="Rebuild the summary first")
    def project(who, conv, actor, name: str, refresh: bool = False):
        return run.project(who, True, name, refresh)

    @command("decisions", "The decision log", query="Words to find")
    def decisions(who, conv, actor, query: str = ""):
        return run.decisions(who, True, query)

    # Models
    @command("model", "Show or switch the model", name="auto, claude/<model>, chatgpt/<model>, ollama/<model>, openrouter/<model>", scope="What it applies to; default is this conversation",
             hours="Only for this many hours")
    def model(who, conv, actor, name: str = "", scope: Literal["conversation", "project", "global"] = "conversation", hours: app_commands.Range[float, 0, 8760] = 0):
        return run.model(who, conv, name, actor, scope, hours)

    @command("models", "Models you can use")
    def models(who, conv, actor):
        return run.models(who)

    @command("memory", "Search what I remember for you", query="Words or topic")
    def memory(who, conv, actor, query: str = ""):
        return run.memory(who, True, query)

    @command("agents", "Agents that are running now")
    def agents(who, conv, actor):
        return run.agents(who)

    @command("agent-status", "Details about one agent", agent="Task id of a running agent, or an agent name")
    def agent_status(who, conv, actor, agent: str):
        return run.agents(who, agent)

    # Owner
    @command("provider-set", "Switch the global model", owner=True, name="auto, claude/<model>, chatgpt/<model>, ollama/<model>, openrouter/<model> or anthropic/<model>")
    def provider_set(who, conv, actor, name: str):
        return run.model(who, conv, name, actor, "global")

    @command("login", "Sign in to Claude or ChatGPT again", owner=True, provider="Which plan; Claude if left out")
    async def login(who, conv, actor, provider: Literal["claude", "chatgpt"] = "claude"):
        return await bot.signin_start(provider, who, actor)

    @command("provider-enable-api", "Ask to enable Anthropic API billing; you confirm it separately", owner=True)
    def enable_api(who, conv, actor):
        app.request_api_billing(who, actor)
        return "I sent you an approval with the details and limits. Nothing changes until you approve it."

    @command("provider-disable-api", "Turn Anthropic API billing off", owner=True)
    def disable_api(who, conv, actor):
        return app.disable_api_billing(who, actor)

    @command("new-channel", "Create a channel, for a project with its own record", owner=True, name="Plain name, e.g. RadioTrack", purpose="What it is for",
             shared="Members can see it")
    async def new_channel(who, conv, actor, name: str, kind: Literal["project", "research", "ops", "channel"] = "project", purpose: str = "", shared: bool = True):
        made, _ = await workspace.create_place(app, who, name, kind, purpose=purpose, shared=shared)
        return f"Created <#{made['external_id']}>."

    @command("delete-channel", "Delete a channel or thread on Discord; its record stays", owner=True, channel="Channel mention or id")
    async def delete_channel(who, conv, actor, channel: str):
        from .discord_workspace import digits

        target = await bot._channel(channel)
        record = app.conversations.find("discord", str(digits(channel))) or bot.place(target, who)
        return await workspace.delete_place(app, record, actor, who)

    @command("setup", "Create the standard categories and channels that are missing", owner=True)
    def setup(who, conv, actor):
        return bot.setup()

    @command("notifications", "Show or change notifications", owner=True, minimum="Least important severity to send", quiet_hours="Like 22:00-07:00, or off", progress="Progress updates everywhere",
             digest="Time of the daily digest like 08:00, or off")
    def notifications(who, conv, actor, minimum: Literal["low", "normal", "high", "critical"] | None = None, quiet_hours: str = "", progress: Progress | None = None, digest: str = ""):
        return run.notifications(who, minimum or "", quiet_hours, progress or "", digest)

    @command("digest", "What happened recently", owner=True, hours="How far back")
    def digest(who, conv, actor, hours: app_commands.Range[int, 1, 744] = 24):
        return app.notifier.digest(hours)

    @command("approvals", "Decisions that wait for you", owner=True)
    def approvals(who, conv, actor):
        return "\n".join(f"`{a['id']}` {a['title']}: {a['detail'][:200]}" for a in app.approvals.listing()) or "Nothing is waiting for you."

    @command("approve", "Approve or decline a waiting decision", owner=True, id="Approval id", decline="Decline instead")
    def approve(who, conv, actor, id: str, decline: bool = False):
        return app.approvals.decide(id, not decline, who, actor)

    @command("config", "Check, reload or export the configuration", owner=True)
    def config(who, conv, actor, action: Literal["status", "validate", "reload", "export"] = "status"):
        return run.config(who, action)

    @command("heartbeat", "Show the last heartbeat or run one", owner=True)
    def heartbeat(who, conv, actor, run_now: bool = False):
        return run.heartbeat(who, run_now)

    @command("logs", "Recent log lines", owner=True)
    def logs(who, conv, actor, count: app_commands.Range[int, 1, 40] = 15, errors_only: bool = False):
        return run.logs(who, count, errors_only)

    for name, text in (("system", "Host and service diagnostics"), ("usage", "Model usage and spending"), ("providers", "Provider health and billing"),
                       ("routing", "How models are chosen"), ("skills", "Installed skills"), ("tools", "Available tools")):
        @command(name, text, owner=True)
        def simple(who, conv, actor, _name=name):
            return getattr(run, _name)(who)

    @command("restart", "Restart the agent; running tasks continue afterwards", owner=True)
    def restart(who, conv, actor):
        asyncio.get_running_loop().call_later(2, lambda: app.request_stop(restart=True))
        return "Restarting. Running tasks continue afterwards."


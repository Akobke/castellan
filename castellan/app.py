"""Application wiring and lifecycle."""
from __future__ import annotations

import asyncio
import base64
import mimetypes
import json
import os
import signal
import sys
import time
from pathlib import Path

from . import __version__, log, verify
from .access import OWNER, Access, Principal, from_key
from .approvals import Approvals
from .backup import open_database
from .browser import Browser
from .bus import Bus
from .config import Config, ConfigError
from .conversations import Conversations, Projects, slugify
from .db import Database, new_id
from .heartbeat import Heartbeat
from .learning import Learning
from .mcp import McpServer
from .mcp_client import McpClient
from .memory import Memory
from .notify import Notifier
from .orchestrator import Orchestrator
from .overrides import Overrides
from .providers import build
from .providers.base import LABELS
from .routing import Router
from .scheduler import Scheduler
from .selfdev import SelfDev
from .servers import Servers, register as register_servers
from .signin import SignIn
from .skills import Skills
from .surface import Surfaces, SurfaceError
from .tools import host, manage, platform as platform_tools, workspace as workspace_tools
from .tools.registry import Registry, safe_name

logger = log.get("app")
RESTART_CODE = 75


class App:
    def __init__(self, cfg: Config, db: Database, providers: dict | None = None):
        self.cfg, self.db, self.bus = cfg, db, Bus()
        self.started = time.time()
        self.providers = providers if providers is not None else build(cfg, db)
        self.access = Access(cfg, db)
        self.overrides = Overrides(cfg, db)
        self.router = Router(cfg, db, self.providers, self.bus, self.access)
        self.registry = Registry()
        host.register(self.registry)
        platform_tools.register(self.registry)
        workspace_tools.register(self.registry)
        manage.register(self.registry)
        register_servers(self.registry)
        self.memory = Memory(cfg, db, self.router, self.bus, self.access)
        self.conversations = Conversations(self)
        self.projects = Projects(self)
        self.notifier = Notifier(self)
        self.approvals = Approvals(self)
        self.servers = Servers(cfg, db, self.approvals, self.notify)
        self.signin = SignIn(self)
        self.surfaces = Surfaces()
        self.skills = Skills(cfg, db, self.registry, self.bus)
        self.browser = Browser(cfg, self.bus)
        self.mcp = McpServer()
        self.mcp_client = McpClient(self)
        self.orchestrator = Orchestrator(self)
        self.learning = Learning(self)
        self.scheduler = Scheduler(self)
        self.heartbeat = Heartbeat(self)
        self.selfdev = SelfDev(self)
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self._restart = False
        self._alerted: dict[str, float] = {}
        self.approvals.on("enable_api_billing", lambda p, actor: self._api_billing(actor))
        self.approvals.on("metered_provider", self._use_metered)
        self.approvals.on("self_update", self._install_update)
        self.approvals.on("protected_setting", self._protected_setting)
        self.approvals.on("delete_channel", lambda p, actor: self.surfaces.channels().manage("delete", p["channel_id"]))
        self.approvals.on("archive_project", lambda p, actor: workspace_tools.archive_project(self, p["project"], actor))
        self.approvals.on("archive_conversation", lambda p, actor: workspace_tools.archive_conversation(self, p["conversation"], actor))

    @classmethod
    def create(cls, home: Path | None = None, **kwargs) -> "App":
        cfg = Config(home)
        cfg.ensure_dirs()
        db = open_database(cfg)
        log.register_secrets(cfg.secrets.values())
        return cls(cfg, db, **kwargs)

    # Settings
    def configure(self, changes: dict, actor: str) -> list[str]:
        """Change configuration files: {"section.key": value}, all or nothing."""
        changed = self.cfg.configure(changes, actor)
        self._reloaded(changed, actor)
        return changed

    def reload(self, actor: str = "file") -> list[str]:
        changed = self.cfg.reload(actor)
        self._reloaded(changed, actor)
        return changed

    def _reloaded(self, changed: list[str], actor: str) -> None:
        self.router._health.clear()
        for provider in self.providers.values():
            if hasattr(provider, "_cache"):
                provider._cache = (0, [])
        self.mcp_client.wake()
        if changed:
            self.db.audit(actor, "config.change", ", ".join(changed))
            self.bus.publish("settings.changed", keys=changed)

    def secrets_changed(self) -> None:
        """Known to the log before anything uses them."""
        log.register_secrets(self.cfg.secrets.values())
        self.router._health.clear()
        self.mcp_client.wake()

    async def _watch_config(self) -> None:
        """Pick up edits to the configuration folder and new secrets. An invalid file changes nothing and is reported once."""
        while True:
            await asyncio.sleep(2)
            try:
                if self.cfg.secrets.changed():
                    self.cfg.secrets.reload()
                    self.secrets_changed()
                if self.cfg.changed():
                    await asyncio.sleep(0.5)  # let an editor finish writing
                    log.event(logger, "configuration reloaded", changed=self.reload())
            except ConfigError as exc:
                log.event(logger, "configuration rejected", problems=str(exc)[:500])
                self.db.audit("file", "config.rejected", str(exc))
                self.notify("The running configuration stays as it was. Fix the file and it is applied by itself.\n"
                            + "\n".join(f"- `{p['file']}`: {p['message']}" for p in exc.problems), title="Configuration not applied", severity="high")
            except Exception:
                logger.exception("configuration watch failed")

    def model_ref(self, ref: str) -> str:
        ref = ref.strip()
        if ref in ("", "auto"):
            return "auto"
        provider, _, model = ref.partition("/")
        if provider not in self.providers or provider == "local":
            raise ValueError(f"unknown provider '{provider}'; use auto, claude, chatgpt, ollama/<model>, openrouter/<model> or anthropic/<model>")
        return f"{provider}/{model or ('default' if provider in ('claude', 'chatgpt', 'anthropic') else 'auto')}"

    def set_model(self, ref: str, actor: str, who: Principal = OWNER, scope: str = "global", seconds: float | None = None) -> str:
        """Scope is global, or conversation:<id>, project:<id> or task:<id>. Only the owner changes the global default."""
        ref = self.model_ref(ref)
        provider = ref.partition("/")[0]
        if refused := self.access.provider(who, provider) if ref != "auto" else "":
            raise ValueError(f"{provider}: {refused}")
        if provider == "anthropic" and not self.providers["anthropic"].authorization():
            raise ValueError("API billing is off. The owner can enable it with /provider-enable-api.")
        if scope == "global":
            self.access.require_owner(who, "change the global model")
            if seconds:
                raise ValueError("a temporary switch needs a conversation, project or task")
            self.configure({"routing.default": ref}, actor)
        else:
            self.overrides.set(scope, "routing.default", ref, actor, seconds)
        return ref

    # API billing: request -> explanation -> the owner's confirmation -> recorded authorization
    def request_api_billing(self, who: Principal, actor: str) -> dict:
        self.access.require_owner(who, "enable API billing")
        if not self.cfg.secrets.get("ANTHROPIC_API_KEY"):
            raise ValueError("No Anthropic API key is stored. Run `castellan set-secret ANTHROPIC_API_KEY` on the host, or set it in the dashboard, then try again.")
        get = self.cfg.get
        return self.approvals.request("enable_api_billing", "Anthropic API billing", (
            "The Anthropic API is billed per token to your Console account, separately from your Claude plan.\n"
            f"Limits: ${get('anthropic.run_limit_usd'):.2f} per run, ${get('anthropic.daily_limit_usd'):.2f} per day, ${get('anthropic.monthly_limit_usd'):.2f} per month.\n"
            "After you approve, it is still used only where you select an `anthropic/...` model. Nothing switches to it by itself. "
            "You can turn it off at any time with /provider-disable-api."), {}, actor)

    def _api_billing(self, actor: str) -> str:
        self.providers["anthropic"].authorize(actor)
        self.router._health.clear()
        return "API billing is on. Select it with a model such as `anthropic/default`; everything else keeps using your plan."

    def disable_api_billing(self, who: Principal, actor: str) -> str:
        self.access.require_owner(who, "change API billing")
        self.providers["anthropic"].revoke(actor)
        if str(self.cfg.get("routing.default")).startswith("anthropic"):
            self.configure({"routing.default": None}, actor)
        self.db.execute("DELETE FROM overrides WHERE path='routing.default' AND value LIKE '\"anthropic%'")
        self.router._health.clear()
        return "API billing is off. Work continues on your plan and the other providers."

    def _use_metered(self, payload: dict, actor: str) -> str:
        task = self.orchestrator.get(payload["task"])
        self.orchestrator.set(task, model_pref=payload["model"])
        if task["state"] == "waiting" and task["wait_reason"] != "question":
            self.orchestrator.resume(task["id"], actor)
        return f"`{task['id']}` continues with {payload['model']}."

    async def _install_update(self, payload: dict, actor: str) -> str:
        message = await self.selfdev.apply(actor)
        asyncio.get_running_loop().call_later(2, lambda: self.request_stop(restart=True))
        return message

    # Conversations
    def principal(self, task: dict) -> Principal:
        name = "" if task["creator"] == "owner" else self.db.scalar("SELECT author_name FROM messages WHERE author=? ORDER BY id DESC LIMIT 1", (task["creator"],))
        return from_key(task["creator"], name or "")

    def conversation(self, channel: str, external_id: str, title: str = "") -> dict:
        """The owner's conversation in a private place."""
        return self.conversations.open(channel, external_id, title, kind="dashboard" if channel == "dashboard" else "dm")

    def receive(self, conversation: dict, text: str, attachments: list[dict] | None = None, who: Principal = OWNER, external_id: str = "") -> dict:
        """A message from someone the access layer let through. Stores it and queues a chat task in one transaction."""
        text = text.strip() or "(see the attached files)"
        self.access.check_quota(who)
        with self.db.tx():
            task = self.orchestrator.submit(text, kind="chat", conversation_id=conversation["id"], attachments=attachments, creator=who.key)
            self.conversations.message(conversation, "user", text, who.key, who.name, attachments, task["id"], external_id=external_id)
            for item in attachments or []:
                self.db.update("artifacts", {"id": item["id"]}, conversation_id=conversation["id"], project_id=conversation["project_id"])
        return task

    async def start_task(self, who: Principal, objective: str, conv: dict | None, thread: bool = True, **options) -> dict:
        """Start background work. In a server channel it gets its own thread, so the channel stays readable."""
        self.access.check_quota(who)
        task = self.orchestrator.submit(objective, conversation_id=conv["id"] if conv else None, creator=who.key, **options)
        surface = self.surfaces.of(conv) if conv else None
        if surface and thread and "threads" in surface.can and conv["kind"] == "channel" and self.cfg.get("discord.task_threads") and surface.connected():
            try:
                kind = "research" if task["role"] == "researcher" else "ops" if task["role"] == "devops" else "task"
                name = self.channel_name(kind, task["title"])
                channel = conv["external_id"].partition(":")[0]
                ident = await surface.create_thread(channel, name, f"**Objective:** {objective[:1500]}\nTask `{task['id']}`. I report progress and the result here.")
                place = self.conversations.open(surface.name, ident, task["title"], "thread", who.key, conv["visibility"], conv["guild_id"],
                                                channel, conv["project_id"], objective[:500])
                self.conversations.message(place, "user", objective, who.key, who.name)
                self.conversations.write(self.conversations.relate(conv, place["id"]))
                self.orchestrator.set(task, conversation_id=place["id"])
            except SurfaceError as exc:
                log.event(logger, "no thread for the task", task=task["id"], reason=str(exc))
        return task

    def channel_name(self, kind: str, title: str) -> str:
        return self.cfg.get("workspace.naming")[kind].format(slug=slugify(title))[:90]

    def reset_conversation(self, conversation: dict) -> None:
        """Start over: the next message gets no history. The record and long-term memory stay."""
        last = self.db.scalar("SELECT MAX(id) FROM messages WHERE conversation_id=?", (conversation["id"],)) or 0
        self.db.update("conversations", {"id": conversation["id"]}, provider_session=None, session_model=None, session_synced=last, history_from=last)
        self.conversations.event(conversation, "fresh_start")

    # Delivery
    def reply(self, task: dict, text: str, store: bool = True, model: str = "", note: str = "") -> int | None:
        """Deliver a task's outcome to where it came from, or to the owner."""
        text, chat = log.redact(text), task["kind"] == "chat"
        event = "scheduled" if task["job_id"] else "task_failed" if task["state"] == "failed" else "task_completed"
        conv = self.conversations.get(task["conversation_id"]) if task["conversation_id"] else None
        if not conv:
            if task["creator"] == "owner":
                self.notify(text, title=task["title"], task=task, event=event, severity="high" if task["state"] == "failed" else "normal")
            return None
        message_id = None
        if store:
            content = text if chat else f"[Task {task['id']} \"{task['title']}\" is {task['state']}]\n{text}"
            message_id = self.conversations.message(conv, "assistant", content, "agent", task_id=task["id"], model=model or task["model_used"])
        self.bus.publish("chat.done", task_id=task["id"], conversation_id=conv["id"], text=text, kind=task["kind"], state=task["state"])
        if not chat:
            self.conversations.write(conv)
        routes = ["thread"] if chat or task["creator"] != "owner" else self.cfg.get("notifications.routes")[event]
        for route in routes:
            if route == "thread" and self.surfaces.owns(conv):
                shown = text if chat or task["state"] != "completed" else f"Task completed. Here is the result.\n\n{text}"
                self.notifier.queue(conv["external_id"], {"text": shown, "title": "" if chat else task["title"], "task_id": task["id"], "kind": task["kind"],
                                                          "state": task["state"], "note": note}, private=task["creator"] == "owner", channel=conv["channel"])
            elif route != "thread":
                link = self.surfaces.link(conv)
                self.notifier.queue("" if route == "dm" else route, {"text": text[:600] + (f"\n{link}" if link else ""), "title": task["title"], "task_id": task["id"],
                                                                     "kind": "notice", "state": task["state"]}, not_before=self.notifier.quiet_until(),
                                    skip=conv["channel"] if route == "dm" and conv["kind"] == "dm" else "")  # the owner reads it there already
        return message_id

    def ask(self, task: dict, question: str) -> None:
        """A background task needs an answer before it can go on."""
        text = f"{question}\n-# Reply here, or use `/task` with id `{task['id']}` and your answer."
        conv = self.conversations.get(task["conversation_id"]) if task["conversation_id"] else None
        if conv:
            self.conversations.message(conv, "assistant", f"[Task {task['id']} asks]\n{question}", "agent", task_id=task["id"])
        self.notifier.send(text, title=f"Question about: {task['title']}", event="needs_input", severity="high", task=task)

    async def report_wait(self, task: dict, exc, asked: bool = False) -> None:
        """A provider cannot be used for now: say what happens, and offer a paid alternative if policy has one.
        `asked` means that the owner was already asked to sign in again."""
        name = {"claude": "Claude subscription", "chatgpt": "ChatGPT plan", "anthropic": "Anthropic API", "openrouter": "OpenRouter", "ollama": "Ollama"}.get(exc.provider, "Model provider")
        head = f"{name} usage limit reached." if exc.kind == "rate_limited" else f"{name} needs attention: {str(exc)[:300]}"
        text = (f"{head} I've saved this task's progress and placed it in the waiting queue. I'll automatically resume when "
                f"{LABELS.get(exc.provider, 'it')} becomes available again.")
        if exc.kind == "rate_limited" and task["creator"] == "owner":
            minutes = self.cfg.get("queue.retry_unknown_reset_s") // 60
            text += f"\nThe limit resets <t:{int(exc.reset_at)}:R>." if exc.reset_at else f"\nNo reset time was reported. I check again every {minutes} minutes."
        conv = self.conversations.get(task["conversation_id"]) if task["conversation_id"] else None
        if conv:
            self.conversations.message(conv, "assistant", text, "agent", task_id=task["id"])
            if self.surfaces.owns(conv):
                self.notifier.queue(conv["external_id"], {"text": text, "title": "" if task["kind"] == "chat" else task["title"], "task_id": task["id"], "kind": "notice",
                                                          "state": "waiting"}, private=task["creator"] == "owner", channel=conv["channel"])
            self.bus.publish("chat.done", task_id=task["id"], conversation_id=conv["id"], text=text, kind="notice", state="waiting")
        elif task["creator"] == "owner" and not self.cfg.get("queue.dm_summary"):
            self.notify(text, title=task["title"], event="provider", task=task)
        if not asked and self.cfg.get("queue.dm_summary") and not self.db.setting(f"queue.limit.{exc.provider}"):
            self.db.set_setting(f"queue.limit.{exc.provider}", time.time())
            self.notifier.send(f"{head} Work that depends on it is saved and waits. /queue shows what is affected.", title="Work is waiting", event="provider",
                               severity="high" if exc.kind != "rate_limited" else "normal")
        if task["kind"] != "chat" and task["creator"] == "owner":
            for model in await self.router.approvable(task["category"] or "conversation", self.principal(task)):
                self.approvals.request("metered_provider", f"Continue \"{task['title'][:60]}\" with {model}",
                                       f"{head} {model} could continue task `{task['id']}` now. It costs money on your {model.partition('/')[0]} account, within your limits. "
                                       "Decline to wait instead.", {"task": task["id"], "model": model}, f"task:{task['id']}", task)
                break

    def report_resume(self, task: dict, provider: str) -> None:
        text = f"{LABELS.get(provider, provider)} is available again. I've resumed this task from its last checkpoint."
        conv = self.conversations.get(task["conversation_id"]) if task["conversation_id"] else None
        if conv and task["kind"] != "chat":
            self.conversations.message(conv, "assistant", text, "agent", task_id=task["id"])
            if self.surfaces.owns(conv):
                self.notifier.queue(conv["external_id"], {"text": text, "title": "", "task_id": task["id"], "kind": "notice", "state": "running"},
                                    private=task["creator"] == "owner", channel=conv["channel"])
        if self.db.setting(f"queue.limit.{provider}"):
            self.db.set_setting(f"queue.limit.{provider}", None)
            if self.cfg.get("queue.dm_summary"):
                self.notifier.send(f"{LABELS.get(provider, provider)} is available again. Waiting work continues.", title="Work resumed", event="provider")

    def notify(self, text: str, title: str = "", conversation_id: str | None = None, task: dict | None = None, event: str = "system",
               severity: str = "normal", buttons: list | None = None) -> None:
        """Queue a message. It stays queued until the chat platform accepts it."""
        self.notifier.send(text, title, event, severity, conversation_id, task, buttons)

    def alert_once(self, key: str, text: str, every: float = 6 * 3600) -> None:
        if time.time() - self._alerted.get(key, 0) > every:
            self._alerted[key] = time.time()
            self.notify(text, title="Attention needed", severity="high")

    # Files
    def add_artifact(self, path: Path, task: dict | None, mime: str | None = None, creator: str = "", project_id: str | None = None) -> str:
        ident = new_id("a")
        self.db.insert("artifacts", id=ident, task_id=task["id"] if task else None, name=path.name, path=str(path), creator=creator or (task or {}).get("creator") or "owner",
                       conversation_id=(task or {}).get("conversation_id"), project_id=project_id or (task or {}).get("project_id"),
                       mime=mime or mimetypes.guess_type(path.name)[0] or "application/octet-stream", created=time.time())
        return ident

    def images(self, attachments: list[dict]) -> list[tuple[str, str]]:
        """Attached pictures in the form models take, up to four."""
        out = []
        for item in attachments:
            path = Path(item["path"])
            if item.get("mime") in ("image/png", "image/jpeg", "image/gif", "image/webp") and path.is_file() and path.stat().st_size <= 5_000_000:
                out.append((item["mime"], base64.b64encode(path.read_bytes()).decode()))
        return out[:4]

    def send_file(self, path: Path, caption: str, task: dict) -> None:
        root = self.orchestrator.get(task["root_id"])
        ident = self.add_artifact(path, root)
        conv = self.conversations.get(root["conversation_id"]) if root["conversation_id"] else None
        if conv:
            self.conversations.message(conv, "assistant", caption or path.name, "agent", attachments=[{"id": ident, "name": path.name, "path": str(path)}], task_id=root["id"])
        if conv and not self.surfaces.owns(conv):
            self.bus.publish("chat.file", conversation_id=conv["id"], artifact=ident, name=path.name)
        elif conv or root["creator"] == "owner":
            self.notifier.queue(conv["external_id"] if conv else "", {"text": caption, "title": "", "task_id": root["id"], "kind": "file", "state": "", "file": str(path)},
                                private=root["creator"] == "owner", channel=conv["channel"] if conv else "")

    def store_upload(self, name: str, data: bytes, mime: str | None, who: Principal = OWNER) -> dict:
        """Keep an uploaded file. It is stored without execute permission and never run."""
        path = self.cfg.dir("artifacts") / f"{new_id()}-{safe_name(name)}"
        path.write_bytes(data)
        path.chmod(0o600)
        kind = mime or mimetypes.guess_type(name)[0] or "application/octet-stream"
        return {"id": self.add_artifact(path, None, kind, who.key), "name": name, "path": str(path), "mime": kind.split(";")[0]}

    # Lifecycle
    async def start(self, interfaces: bool = True) -> None:
        await self.mcp.start()
        await self.skills.start()
        recovered = self.orchestrator.recover()
        log.event(logger, "started", version=__version__, home=str(self.cfg.home), recovered_tasks=recovered)
        if self.cfg.problems:
            self.notify("These files are invalid, so I started with their last valid version:\n" + "\n".join(f"- `{p['file']}`: {p['message']}" for p in self.cfg.problems),
                        title="Configuration problem", severity="high")
        self._spawn(self.orchestrator.loop(), "orchestrator")
        self._spawn(self._watch_config(), "configuration")
        self._spawn(self.mcp_client.loop(), "MCP servers")
        self._spawn(self.learning.loop(), "learning")
        if interfaces:
            from .discord_bot import DiscordBot
            from .telegram_bot import TelegramBot
            from .web.api import serve as serve_dashboard

            self._spawn(self.scheduler.loop(), "scheduler")
            self._spawn(self.heartbeat.loop(), "heartbeat")
            self._spawn(serve_dashboard(self), "dashboard")
            self.surfaces.add(DiscordBot(self))
            self.surfaces.add(TelegramBot(self))
            self._spawn(self._upkeep(), "upkeep")
            for surface in self.surfaces:
                self._spawn(surface.run(), surface.name)
            self._spawn(self._healthy_later(), "healthy")
            self._spawn(self._pulse(), "pulse")

    async def _upkeep(self) -> None:
        """Conversation records, digests, reminders and expired approvals, once a minute."""
        while True:
            await asyncio.sleep(60)
            for step in (self.conversations.maintain, self.conversations.compact, self.notifier.maintain, self.notifier.settle, self.approvals.expire, lambda: workspace_tools.tidy(self)):
                try:
                    done = step()
                    if asyncio.iscoroutine(done):
                        await done
                except Exception:
                    logger.exception("upkeep step failed")

    def _protected_setting(self, payload: dict, actor: str) -> str:
        self.configure({payload["path"]: payload["value"]}, actor)
        return f"{payload['path']} is now {json.dumps(self.cfg.get(payload['path']))}."

    async def _pulse(self) -> None:
        """Write down what runs and which chat platforms are connected, for `castellan verify`. Only when it changed."""
        file, written, commit = self.cfg.dir("run") / "status.json", "", await asyncio.to_thread(verify.commit)
        while True:
            discord = self.surfaces.get("discord")  # these two are read by earlier versions, for example while an update is undone
            state = json.dumps({"pid": os.getpid(), "started": self.started, "commit": commit, "discord": discord.state, "discord_connected": discord.connected(),
                                "platforms": {s["name"]: s for s in self.surfaces.status()}})
            if state != written:
                part = file.with_suffix(".part")
                part.write_text(state)
                os.replace(part, file)
                written = state
            await asyncio.sleep(1)

    async def _healthy_later(self) -> None:
        await asyncio.sleep(60)
        self.selfdev.mark_healthy()

    def _spawn(self, coro, name: str) -> None:
        async def guard():
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("%s stopped unexpectedly", name)
                if name in ("orchestrator", "dashboard", "scheduler"):
                    self.request_stop(restart=True)  # essential parts: let the service manager start us fresh

        self._tasks.append(asyncio.create_task(guard(), name=name))

    def component_status(self) -> dict[str, bool]:
        return {t.get_name(): not t.done() for t in self._tasks if t.get_name() != "healthy"}

    def request_stop(self, restart: bool = False) -> None:
        self._restart = self._restart or restart
        self._stop.set()

    stopping = False

    async def stop(self) -> None:
        log.event(logger, "stopping")
        self.stopping = True
        self.bus.publish("stopping")  # open dashboard pages hang up by themselves
        await self.signin.stop()
        await self.orchestrator.stop()
        await self.scheduler.stop()
        self.conversations.flush()
        for surface in self.surfaces:
            await surface.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.mcp_client.stop()
        await self.browser.stop()
        await self.mcp.stop()
        for provider in self.providers.values():
            await provider.close()
        self.db.close()

    async def run_forever(self) -> int:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, self.request_stop)
        await self.start()
        await self._stop.wait()
        try:
            await asyncio.wait_for(self.stop(), 45)
        except asyncio.TimeoutError:
            logger.error("shutdown took too long; exiting anyway")
        return RESTART_CODE if self._restart else 0


def serve(home: Path | None = None) -> int:
    app = App.create(home)
    log.setup(app.cfg.dir("logs"), app.cfg.get("retention.logs_mb"))
    lock = _single_instance(app.cfg.home / "run" / "castellan.lock")
    if lock is None:
        print("Castellan is already running for this data directory.", file=sys.stderr)
        return 1

    async def main() -> int:
        return await app.run_forever()

    code = asyncio.run(main())
    lock.close()
    if code == RESTART_CODE and not os.environ.get("CASTELLAN_SERVICE"):
        os.execv(sys.executable, [sys.executable, "-m", "castellan", "serve"])  # started by hand: restart in place
    return code


def _single_instance(path: Path):
    import fcntl

    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.write(str(os.getpid()))
    handle.flush()
    return handle

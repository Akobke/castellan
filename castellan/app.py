"""Application wiring and lifecycle."""
from __future__ import annotations

import asyncio
import mimetypes
import os
import signal
import sys
import time
from pathlib import Path

from . import __version__, log
from .browser import Browser
from .bus import Bus
from .config import Config, merge, validate_override
from .db import Database, new_id
from .heartbeat import STANDING, Heartbeat
from .mcp import McpServer
from .memory import Memory
from .orchestrator import Orchestrator
from .providers import build
from .routing import Router
from .scheduler import Scheduler
from .selfdev import SelfDev
from .skills import Skills
from .tools import host, platform as platform_tools
from .tools.registry import Registry, safe_name

logger = log.get("app")
RESTART_CODE = 75


class App:
    def __init__(self, cfg: Config, db: Database, providers: dict | None = None):
        self.cfg, self.db, self.bus = cfg, db, Bus()
        self.started = time.time()
        self.providers = providers if providers is not None else build(cfg, db)
        self.router = Router(cfg, db, self.providers, self.bus)
        self.registry = Registry()
        host.register(self.registry)
        platform_tools.register(self.registry)
        self.memory = Memory(cfg, db, self.router, self.bus)
        self.skills = Skills(cfg, db, self.registry, self.bus)
        self.browser = Browser(cfg, self.bus)
        self.mcp = McpServer()
        self.orchestrator = Orchestrator(self)
        self.scheduler = Scheduler(self)
        self.heartbeat = Heartbeat(self)
        self.selfdev = SelfDev(self)
        self.discord = None
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self._restart = False
        self._alerted: dict[str, float] = {}

    @classmethod
    def create(cls, home: Path | None = None, **kwargs) -> "App":
        cfg = Config(home)
        cfg.ensure_dirs()
        db = Database(cfg.db_path)
        db.migrate()
        os.chmod(cfg.db_path, 0o600)
        cfg.set_overrides(db.setting("config.overrides", {}))
        log.register_secrets(cfg.secrets.values())
        return cls(cfg, db, **kwargs)

    # Settings
    def configure(self, changes: dict, actor: str) -> None:
        """Apply {"dotted.path": value} overrides, all or nothing."""
        overrides = self.db.setting("config.overrides", {})
        for path, value in changes.items():
            validate_override(path, value)
            node: dict = {}
            leaf = node
            parts = path.split(".")
            for part in parts[:-1]:
                leaf = leaf.setdefault(part, {})
            leaf[parts[-1]] = value
            if isinstance(value, dict):  # maps are replaced, not merged, so entries can be removed
                target = overrides
                for part in parts[:-1]:
                    target = target.setdefault(part, {})
                target[parts[-1]] = value
            else:
                overrides = merge(overrides, node)
        self.db.set_setting("config.overrides", overrides)
        self.cfg.set_overrides(overrides)
        self.router._health.clear()
        for provider in self.providers.values():
            if hasattr(provider, "_cache"):
                provider._cache = (0, [])
        self.db.audit(actor, "settings.change", ", ".join(f"{k}={v}" for k, v in changes.items()))
        self.bus.publish("settings.changed", keys=list(changes))

    def set_model(self, ref: str, actor: str) -> str:
        if ref != "auto":
            provider, _, model = ref.partition("/")
            if provider not in self.providers or provider == "local":
                raise ValueError(f"unknown provider '{provider}'; use auto, claude, ollama/<model> or openrouter/<model>")
            ref = f"{provider}/{model or ('default' if provider == 'claude' else 'auto')}"
        self.configure({"routing.override": ref}, actor)
        return ref

    # Conversations
    def conversation(self, channel: str, external_id: str, title: str = "") -> dict:
        now = time.time()
        self.db.execute("INSERT INTO conversations(id, channel, external_id, title, created, updated) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(channel, external_id) DO UPDATE SET updated=excluded.updated", (new_id("c"), channel, external_id, title, now, now))
        return self.db.one("SELECT * FROM conversations WHERE channel=? AND external_id=?", (channel, external_id))

    def receive(self, conversation: dict, text: str, attachments: list[dict] | None = None) -> dict:
        """An authenticated owner message. Stores it and queues a chat task in one transaction."""
        text = text.strip() or "(see the attached files)"
        with self.db.tx():
            task = self.orchestrator.submit(text, kind="chat", conversation_id=conversation["id"], attachments=attachments)
            self.db.insert("messages", conversation_id=conversation["id"], role="user", content=text, attachments=attachments or [],
                           task_id=task["id"], created=time.time())
        return task

    def reset_conversation(self, conversation: dict) -> None:
        """Start over: the next message gets no history. Long-term memory stays."""
        self.db.execute("DELETE FROM messages WHERE conversation_id=?", (conversation["id"],))
        self.db.update("conversations", {"id": conversation["id"]}, provider_session=None, session_model=None, session_synced=0)

    # Delivery
    def reply(self, task: dict, text: str, store: bool = True, model: str = "") -> int | None:
        """Deliver a task's outcome to where it came from, or to the owner's default channel."""
        text = log.redact(text)
        if not task["conversation_id"]:
            self.notify(text, title=task["title"], task=task)
            return None
        conv = self.db.one("SELECT * FROM conversations WHERE id=?", (task["conversation_id"],))
        message_id = None
        if store:
            content = text if task["kind"] == "chat" else f"[Task {task['id']} \"{task['title']}\" is {task['state']}]\n{text}"
            message_id = self.db.insert("messages", conversation_id=conv["id"], role="assistant", content=content, task_id=task["id"],
                                        model=model or task["model_used"], created=time.time())
        if conv["channel"] == "discord":
            self._outbox(conv["external_id"], {"text": text, "title": "" if task["kind"] == "chat" else task["title"], "task_id": task["id"],
                                               "kind": task["kind"], "state": task["state"]})
        self.bus.publish("chat.done", task_id=task["id"], conversation_id=conv["id"], text=text, kind=task["kind"], state=task["state"])
        return message_id

    def notify(self, text: str, title: str = "", conversation_id: str | None = None, task: dict | None = None) -> None:
        """Queue a message for the owner. It stays queued until Discord accepts it."""
        text, target = log.redact(text), ""
        if conversation_id:
            conv = self.db.one("SELECT * FROM conversations WHERE id=?", (conversation_id,))
            if conv and conv["channel"] == "discord":
                target = conv["external_id"]
            elif conv:
                self.db.insert("messages", conversation_id=conv["id"], role="assistant", content=text, created=time.time())
        self._outbox(target, {"text": text, "title": title, "task_id": task["id"] if task else "", "kind": "notice", "state": task["state"] if task else ""})
        self.bus.publish("notification", title=title, text=text)

    def _outbox(self, target: str, payload: dict) -> None:
        self.db.insert("outbox", channel="discord", target=target, payload=payload, created=time.time())
        self.bus.publish("outbox")

    def alert_once(self, key: str, text: str, every: float = 6 * 3600) -> None:
        if time.time() - self._alerted.get(key, 0) > every:
            self._alerted[key] = time.time()
            self.notify(text, title="Attention needed")

    def add_artifact(self, path: Path, task_id: str | None, mime: str | None = None) -> str:
        ident = new_id("a")
        self.db.insert("artifacts", id=ident, task_id=task_id, name=path.name, path=str(path),
                       mime=mime or mimetypes.guess_type(path.name)[0] or "application/octet-stream", created=time.time())
        return ident

    def send_file(self, path: Path, caption: str, task: dict) -> None:
        ident = self.add_artifact(path, task["root_id"])
        root = self.orchestrator.get(task["root_id"])
        conv = self.db.one("SELECT * FROM conversations WHERE id=?", (root["conversation_id"],)) if root["conversation_id"] else None
        if conv and conv["channel"] != "discord":
            self.db.insert("messages", conversation_id=conv["id"], role="assistant", content=caption or path.name, task_id=root["id"],
                           attachments=[{"id": ident, "name": path.name, "path": str(path)}], created=time.time())
            self.bus.publish("chat.file", conversation_id=conv["id"], artifact=ident, name=path.name)
        else:
            self._outbox(conv["external_id"] if conv else "", {"text": caption, "title": "", "task_id": root["id"], "kind": "file", "state": "", "file": str(path)})

    def store_upload(self, name: str, data: bytes, mime: str | None) -> dict:
        path = self.cfg.dir("artifacts") / f"{new_id()}-{safe_name(name)}"
        path.write_bytes(data)
        kind = mime or mimetypes.guess_type(name)[0] or "application/octet-stream"
        return {"id": self.add_artifact(path, None, kind), "name": name, "path": str(path), "mime": kind.split(";")[0]}

    # Lifecycle
    async def start(self, interfaces: bool = True) -> None:
        if not self.heartbeat.file.exists():
            self.heartbeat.file.write_text(STANDING)
        await self.mcp.start()
        await self.skills.start()
        recovered = self.orchestrator.recover()
        log.event(logger, "started", version=__version__, home=str(self.cfg.home), recovered_tasks=recovered)
        self._spawn(self.orchestrator.loop(), "orchestrator")
        if interfaces:
            from .discord_bot import DiscordBot
            from .web.api import serve as serve_dashboard

            self._spawn(self.scheduler.loop(), "scheduler")
            self._spawn(self.heartbeat.loop(), "heartbeat")
            self._spawn(serve_dashboard(self), "dashboard")
            self.discord = DiscordBot(self)
            self._spawn(self.discord.run(), "discord")
            self._spawn(self._healthy_later(), "healthy")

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

    async def stop(self) -> None:
        log.event(logger, "stopping")
        await self.orchestrator.stop()
        await self.scheduler.stop()
        if self.discord:
            await self.discord.close()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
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
        print("Castellan is already running for this home directory.", file=sys.stderr)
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

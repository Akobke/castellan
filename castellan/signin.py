"""Signing in to Claude or ChatGPT again from Discord or the dashboard.

This starts the provider's own program (`claude auth login` or `codex login --device-auth`) on the host and passes on what it prints:
the address of the provider's sign-in page and, for ChatGPT, the short code to enter there. The owner signs in on the provider's page.
Claude's page then shows a one-time code, which is handed to the waiting program. It is not stored or logged, and is useless to anything
else, because it belongs to this one attempt. Passwords and tokens never pass through Castellan; the program keeps its own credentials.
"""
from __future__ import annotations

import asyncio
import contextlib
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import log
from .access import Principal
from .providers.base import LABELS

logger = log.get("signin")
LIFETIME = 15 * 60
CODE = re.compile(r"[\w.~-]{16,}#[\w.~-]{16,}")  # what Claude's page shows
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


@dataclass
class Attempt:
    provider: str
    proc: asyncio.subprocess.Process
    url: str = ""
    user_code: str = ""  # shown to the owner, to type on the provider's page
    needs_code: bool = False  # the page shows a code that has to come back
    expires: float = field(default_factory=lambda: time.time() + LIFETIME)
    output: str = ""
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    outcome: str = ""
    ok: bool = False

    def public(self) -> dict:
        return {"provider": self.provider, "label": LABELS[self.provider], "url": self.url, "user_code": self.user_code, "needs_code": self.needs_code, "expires": self.expires}


class SignIn:
    def __init__(self, app):
        self.app = app
        self.attempts: dict[str, Attempt] = {}

    def _provider(self, name: str):
        provider = self.app.providers.get(name)
        if not provider or not getattr(provider, "login_args", ()):
            raise ValueError("sign-in works for claude and chatgpt")
        return provider

    async def start(self, name: str, who: Principal, actor: str) -> dict:
        self.app.access.require_owner(who, "sign in to providers")
        provider = self._provider(name)
        binary = provider.binary()
        if not binary:
            raise ValueError(f"{'Claude Code' if name == 'claude' else 'Codex'} is not installed on the host. Run ./install.sh there first.")
        await self.cancel(name)
        env = provider.env() | {"BROWSER": "/usr/bin/true"}  # the owner is elsewhere, so no browser opens on the host
        proc = await asyncio.create_subprocess_exec(binary, *provider.login_args, env=env, cwd=self.app.cfg.dir("run"), stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
        attempt = self.attempts[name] = Attempt(name, proc)
        attempt.task = asyncio.create_task(self._follow(attempt, provider, actor))
        self.app.db.audit(actor, "signin.start", name)
        with contextlib.suppress(asyncio.TimeoutError):
            async with asyncio.timeout(30):
                while not attempt.outcome and not self._ready(attempt, provider):
                    attempt.changed.clear()
                    await attempt.changed.wait()
        if attempt.outcome:
            raise ValueError(attempt.outcome)
        if not attempt.url:
            await self.cancel(name)
            raise ValueError(f"{LABELS[name]}'s program did not show a sign-in address. Sign in on the host instead: {provider.default_command} {' '.join(provider.login_args)}")
        return attempt.public()

    def _ready(self, attempt: Attempt, provider) -> bool:
        """Read the address and code from what the program printed. Only the provider's own pages are passed on."""
        text = ANSI.sub("", attempt.output)
        for url in re.findall(r"https://[^\s\"'<>]+", text):
            host = urlsplit(url).hostname or ""
            if any(host == h or host.endswith("." + h) for h in provider.login_hosts):
                attempt.url = url
        attempt.needs_code = attempt.provider == "claude"
        if not attempt.needs_code:
            found = re.search(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,6}\b", text)
            attempt.user_code = found[0] if found else ""
            return bool(attempt.url and attempt.user_code)
        return bool(attempt.url) and "code" in text.partition(attempt.url)[2].lower()

    async def _follow(self, attempt: Attempt, provider, actor: str) -> None:
        name, label = attempt.provider, LABELS[attempt.provider]
        try:
            async with asyncio.timeout(LIFETIME):
                while chunk := await attempt.proc.stdout.read(4096):
                    attempt.output = (attempt.output + chunk.decode(errors="replace"))[-20000:]
                    attempt.changed.set()
                await attempt.proc.wait()
            provider.forget()
            self.app.router.forget(name)
            health = await self.app.router.health(name, fresh=True)
            if attempt.proc.returncode == 0 and health.kind not in ("auth", "billing", "credentials", "disabled", "unavailable"):
                attempt.ok, attempt.outcome = True, f"You are signed in to {label} again."
                self.app.db.set_setting(f"signin.known.{name}", True)
                self.app.db.set_setting(f"signin.asked.{name}", None)
                woken = self.app.orchestrator.wake_waiting(("auth", "credentials", "billing"))
                if woken:
                    attempt.outcome += f" {woken} waiting task{'s' if woken > 1 else ''} will continue."
            elif attempt.proc.returncode == 0:
                attempt.outcome = f"The sign-in ended, but {label} cannot be used yet: {health.detail}"
            else:
                said = ANSI.sub("", attempt.output).replace("Paste code here if prompted >", "").strip().splitlines()
                attempt.outcome = f"The sign-in did not work. {label} said: {log.redact(said[-1].strip())[-300:] if said else 'nothing'}"
        except TimeoutError:
            attempt.outcome = "The sign-in took longer than 15 minutes and was closed. Start it again."
        finally:
            await provider._stop(attempt.proc)
            if self.attempts.get(name) is attempt:
                del self.attempts[name]
            if not attempt.outcome:
                attempt.outcome = "The sign-in was cancelled."
            attempt.output = ""
            attempt.changed.set()
            self.app.db.audit(actor, "signin.done" if attempt.ok else "signin.failed", name)
            log.event(logger, "sign-in ended", provider=name, ok=attempt.ok)
            self.app.bus.publish("signin", provider=name, ok=attempt.ok, text=attempt.outcome)
        if not attempt.needs_code:  # nobody is waiting for an answer, so say it
            self.app.notify(attempt.outcome, title=f"{label} sign-in", event="provider", severity="high")

    def waiting(self, name: str) -> bool:
        return name in self.attempts and self.attempts[name].needs_code

    async def submit(self, name: str, code: str, who: Principal) -> str:
        """Hand over the code from Claude's page. The program checks it."""
        self.app.access.require_owner(who, "sign in to providers")
        attempt, code = self.attempts.get(name), code.strip()
        if not attempt or not attempt.needs_code:
            raise ValueError("this sign-in is no longer open. Start a new one.")
        if not CODE.fullmatch(code):
            raise ValueError("that is not the whole code. Copy all of it, with the # in the middle.")
        attempt.proc.stdin.write(code.encode() + b"\n")
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            await attempt.proc.stdin.drain()
        with contextlib.suppress(asyncio.TimeoutError):
            async with asyncio.timeout(60):
                await asyncio.shield(attempt.task)
        return attempt.outcome or "Still checking. I will tell you when it is done."

    async def cancel(self, name: str) -> None:
        if attempt := self.attempts.get(name):
            attempt.task.cancel()
            await asyncio.gather(attempt.task, return_exceptions=True)

    async def stop(self) -> None:
        for name in list(self.attempts):
            await self.cancel(name)

    def prompt(self, name: str, health_kind: str = "auth") -> bool:
        """Ask the owner to sign in again, once a day while it stays necessary. A plan that was never set up does not nag."""
        db = self.app.db
        if health_kind != "auth" or not getattr(self.app.providers.get(name), "login_args", ()):
            return False
        if name != "claude" and not db.setting(f"signin.known.{name}"):
            return False
        if time.time() - (db.setting(f"signin.asked.{name}") or 0) > 86400:
            db.set_setting(f"signin.asked.{name}", time.time())
            self.app.notifier.send(f"Your {LABELS[name]} sign-in has expired or is missing. Work that needs it is saved and waits.\nPress the button, or use `/login`. "
                                   "It takes about a minute and works from your phone.", title=f"Sign in to {LABELS[name]}", event="provider", severity="high",
                                   buttons=[{"label": "Sign in", "id": f"signin:{name}:start", "style": "primary"}])
        return True



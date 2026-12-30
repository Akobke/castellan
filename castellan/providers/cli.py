"""What the two command-line providers (Claude Code and Codex) share."""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
from pathlib import Path

from .base import AgentRequest, Provider

# Everything else in Castellan's environment, API keys above all, never reaches a child process.
ENV_ALLOW = {
    "HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "XDG_RUNTIME_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE",
    "NODE_EXTRA_CA_CERTS",
}


class CliProvider(Provider):
    billing = "subscription"
    default_command = ""
    login_args: tuple[str, ...] = ()  # the program's own sign-in, started by signin.py
    login_hosts: tuple[str, ...] = ()  # where its sign-in page may be

    def __init__(self, cfg):
        self.cfg = cfg

    def binary(self) -> str | None:
        command = self.cfg.get(f"{self.settings}.command")
        if found := shutil.which(command):
            return found
        local = Path.home() / ".local/bin" / self.default_command  # where the native installers put it
        return str(local) if command == self.default_command and local.exists() else None

    @property
    def settings(self) -> str:
        return self.name

    def env(self) -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if k in ENV_ALLOW} | {"TERM": "dumb"}

    def forget(self) -> None:
        """Drop everything remembered about the account, after a sign-in."""

    @staticmethod
    def _prompt(req: AgentRequest) -> str:
        if req.session_id and req.prompt_if_resumed:
            return req.prompt_if_resumed
        if len(req.messages) == 1:
            return req.messages[0]["content"]
        history = "\n\n".join(f"[{m['role']}]\n{m['content']}" for m in req.messages[:-1])
        return f"<conversation_so_far>\n{history}\n</conversation_so_far>\n\n{req.messages[-1]['content']}"

    @staticmethod
    async def _stop(proc: asyncio.subprocess.Process) -> None:
        for sig, wait in ((signal.SIGTERM, 8), (signal.SIGKILL, 5)):
            if proc.returncode is not None:
                return
            with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS says "not permitted" about one that has just ended
                os.killpg(proc.pid, sig)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), wait)

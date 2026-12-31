"""Host administration: shell and files. No denylist; the agent owns this machine."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import mimetypes
import os
import signal
from pathlib import Path

from ..db import new_id
from .registry import Registry, RunContext, ToolResult, params

INT = {"type": "integer"}
SECRET_ENV = ("CASTELLAN_", "ANTHROPIC_", "CLAUDE_CODE_USE_")


def child_env() -> dict[str, str]:
    """The agent's shell never inherits Castellan's secrets or anything that could switch Claude to API billing."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(SECRET_ENV) and k != "CLAUDE_CODE_OAUTH_TOKEN"}
    env.setdefault("DEBIAN_FRONTEND", "noninteractive")
    env["PATH"] = env.get("PATH", "/usr/bin:/bin") + f":{Path.home()}/.local/bin:/usr/local/sbin:/usr/sbin:/sbin"
    return env


async def run_shell(command: str | list[str], cwd: str | Path, timeout: float, stdin: bytes = b"") -> tuple[int | None, str]:
    """Run with bash, or a list as a program with its arguments. Returns (exit code, output); the exit code is None on timeout."""
    proc = await asyncio.create_subprocess_exec(
        *(("bash", "-c", command) if isinstance(command, str) else command), cwd=str(cwd), env=child_env(),
        stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    chunks: list[bytes] = []
    size = 0

    async def pump():
        nonlocal size
        while data := await proc.stdout.read(65536):
            size += len(data)
            chunks.append(data)
            while size > 5_000_000 and len(chunks) > 2:  # keep the head and the tail of huge output
                size -= len(chunks.pop(1))

    async def feed():
        with contextlib.suppress(ConnectionError):  # it ended without reading everything
            proc.stdin.write(stdin)
            await proc.stdin.drain()
        proc.stdin.close()

    reader = asyncio.create_task(pump())
    writer = asyncio.create_task(feed()) if stdin else None
    code: int | None
    try:
        code = await asyncio.wait_for(proc.wait(), timeout)
        # A daemon started by the command may hold the pipe open, so do not wait for it forever.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(reader), 2)
    except asyncio.TimeoutError:
        code = None
    finally:
        if proc.returncode is None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, sig)
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(proc.wait(), 3)
                    break
        reader.cancel()
        if writer:
            writer.cancel()
    return code, b"".join(chunks).decode(errors="replace")


def register(reg: Registry) -> None:
    def resolve(ctx: RunContext, path: str) -> Path:
        p = Path(path).expanduser()
        return p if p.is_absolute() else ctx.app.cfg.workspace / p

    @reg.tool("shell", "host", "Run a bash command on this host. You own the machine; use sudo when you need root. "
              "Non-interactive: pass -y style flags. Use background=true for commands that outlive the call and "
              "systemd or launchd for services that must survive a restart.",
              params(["command"], command="The command", cwd="Working directory",
                     timeout_s={**INT, "description": "Maximum 14400"}, background={"type": "boolean"}), owner_only=True)
    async def shell(ctx, command, cwd="", timeout_s=0, background=False):
        timeout_s = timeout_s or ctx.app.cfg.get("tools.shell_timeout_s")
        directory = resolve(ctx, cwd) if cwd else ctx.app.cfg.workspace
        ctx.app.db.audit(f"agent:{ctx.agent}", "shell", f"[{ctx.task_id}] {command}")
        if background:
            logfile = ctx.app.cfg.dir("logs") / f"bg-{new_id()}.log"
            with open(logfile, "wb") as out:
                proc = await asyncio.create_subprocess_exec(
                    "bash", "-c", command, cwd=str(directory), env=child_env(), stdin=asyncio.subprocess.DEVNULL,
                    stdout=out, stderr=out, start_new_session=True)
            return f"Started pid {proc.pid}, output in {logfile}"
        code, output = await run_shell(command, directory, min(max(timeout_s, 1), 14400))
        if code is None:
            return ToolResult(f"Timed out after {timeout_s}s and was stopped.\n{output}", ok=False)
        return ToolResult(f"exit {code}\n{output}", ok=code == 0)

    @reg.tool("read_file", "host", "Read a text file with line numbers.",
              params(["path"], path="File path", offset={**INT, "description": "First line, from 1"}, limit={**INT, "description": "Default 800"}), owner_only=True)
    async def read_file(ctx, path, offset=1, limit=800):
        p = resolve(ctx, path)
        text = await asyncio.to_thread(p.read_text, "utf-8", "replace")
        lines = text.splitlines()
        first = max(offset, 1)
        part = lines[first - 1:first - 1 + limit]
        more = f"\n[{len(lines)} lines in total]" if len(part) < len(lines) else ""
        return "\n".join(f"{first + i}\t{ln}" for i, ln in enumerate(part)) + more

    @reg.tool("write_file", "host", "Create or overwrite a file. Parent directories are created.",
              params(["path", "content"], path="File path", content="Full content"), owner_only=True)
    async def write_file(ctx, path, content):
        p = resolve(ctx, path)
        p.parent.mkdir(parents=True, exist_ok=True)
        existed = p.exists()
        await asyncio.to_thread(p.write_text, content)
        ctx.app.db.audit(f"agent:{ctx.agent}", "write_file", f"[{ctx.task_id}] {p}")
        return f"{'Overwrote' if existed else 'Created'} {p} ({len(content)} characters)"

    @reg.tool("edit_file", "host", "Replace exact text in a file. old_text must be unique unless replace_all is true.",
              params(["path", "old_text", "new_text"], path="File path", old_text="Exact text to find",
                     new_text="Replacement", replace_all={"type": "boolean"}), owner_only=True)
    async def edit_file(ctx, path, old_text, new_text, replace_all=False):
        p = resolve(ctx, path)
        text = await asyncio.to_thread(p.read_text)
        count = text.count(old_text) if old_text else 0
        if count == 0:
            return ToolResult("old_text was not found", ok=False)
        if count > 1 and not replace_all:
            return ToolResult(f"old_text appears {count} times; add context or set replace_all", ok=False)
        await asyncio.to_thread(p.write_text, text.replace(old_text, new_text))
        ctx.app.db.audit(f"agent:{ctx.agent}", "edit_file", f"[{ctx.task_id}] {p}")
        return f"Replaced {count if replace_all else 1} occurrence(s) in {p}"

    @reg.tool("view_image", "host", "Look at an image file yourself. If your model has no vision, use analyze_image.",
              params(["path"], path="Image path"))
    async def view_image(ctx, path):
        p = resolve(ctx, path)
        mime = mimetypes.guess_type(p.name)[0] or ""
        if mime not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
            return ToolResult(f"{p.name} is not a PNG, JPEG, GIF or WebP image", ok=False)
        data = await asyncio.to_thread(p.read_bytes)
        if len(data) > 5_000_000:
            return ToolResult("Image is over 5 MB; resize it first", ok=False)
        return ToolResult(f"{p.name}, {len(data)} bytes", images=[(mime, base64.b64encode(data).decode())])

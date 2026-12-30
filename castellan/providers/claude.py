"""Claude through the official Claude Code CLI and the owner's own subscription.

Billing guarantees, enforced here because each one alone has a gap:
  1. The child environment is an allowlist, so API keys, cloud-provider switches
     and custom endpoints never reach the CLI.
  2. ANTHROPIC_CONFIG_DIR points at an empty directory. Otherwise an `ant` login
     could take over, with API billing, once the subscription login expires.
  3. `claude auth status` must report a claude.ai login before any run.
  4. The stream's `init` event must report apiKeySource "none", else the run is killed.
  5. Usage credits (pay-as-you-go) stop the run unless the owner allowed them.

Castellan never reads, stores or forwards Claude credentials. The CLI manages them.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import tempfile
import time
from pathlib import Path

from .. import log
from .base import (STREAMING, STRUCTURED, TEXT, TOOLS, VISION, AgentRequest, AgentResult, Health, ModelInfo, Provider,
                   ProviderError)

logger = log.get("claude")

ENV_ALLOW = {
    "HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "XDG_RUNTIME_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE",
    "NODE_EXTRA_CA_CERTS",
    # Official subscription settings for Claude Code. Neither can cause API billing.
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN",
}
NATIVE_WEB = ("WebSearch", "WebFetch")
_KINDS = {
    "authentication_failed": "auth", "oauth_org_not_allowed": "auth", "account_on_hold": "auth",
    "billing_error": "billing", "rate_limit": "rate_limited", "overloaded": "unavailable", "invalid_api_key": "credentials",
    "server_error": "unavailable", "model_not_found": "capability", "invalid_request": "failed",
}


def classify_error(category: str | None, text: str) -> str:
    if category in _KINDS:
        return _KINDS[category]
    low = text.lower()
    if re.search(r"invalid (x-)?api[- ]key|invalid bearer", low):
        return "credentials"
    if re.search(r"failed to authenticate|not logged in|login (expired|reached)|/login|oauth", low):
        return "auth"
    if re.search(r"usage credits|credit balance", low):
        return "billing"
    if re.search(r"(session|weekly|usage|opus|sonnet|fable) limit|hit your .*limit|rate.?limit", low):
        return "rate_limited"
    if re.search(r"connection (error|refused|reset)|enotfound|econn|etimedout|network|dns|unable to connect", low):
        return "network"
    if re.search(r"overloaded|\b5\d\d\b|timed? ?out", low):
        return "unavailable"
    if "prompt is too long" in low:
        return "context"
    return "failed"


class ClaudeProvider(Provider):
    name = "claude"
    billing = "subscription"

    def __init__(self, cfg):
        self.cfg = cfg
        self.limits: dict = {}
        self._auth: tuple[float, Health] | None = None
        self._blocked: tuple[Health, float] | None = None  # (state, ask again after)
        self._lock = asyncio.Lock()

    # Environment and authentication
    def binary(self) -> str | None:
        command = self.cfg.get("claude.command")
        found = shutil.which(command)
        if found:
            return found
        local = Path.home() / ".local/bin/claude"  # the native installer's location
        return str(local) if command == "claude" and local.exists() else None

    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k in ENV_ALLOW}
        empty = self.cfg.home / "run" / "no-anthropic-profile"
        empty.mkdir(parents=True, exist_ok=True)
        env.update({
            "TERM": "dumb",
            "ANTHROPIC_CONFIG_DIR": str(empty),
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
            "ENABLE_TOOL_SEARCH": "false",
            "DISABLE_AUTOUPDATER": "1",
            # Delegation and long commands can legitimately run for hours.
            "MCP_TOOL_TIMEOUT": str(24 * 3600 * 1000),
            "CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT": "0",
            "MAX_MCP_OUTPUT_TOKENS": "40000",
        })
        return env

    async def auth_status(self) -> dict:
        binary = self.binary()
        if not binary:
            raise ProviderError("unavailable", "Claude Code CLI not found. Install: https://code.claude.com/docs/en/setup")
        proc = await asyncio.create_subprocess_exec(
            binary, "auth", "status", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, env=self.env())
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 30)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise ProviderError("unavailable", "`claude auth status` timed out") from None
        try:
            return json.loads(out)
        except ValueError:
            raise ProviderError("unavailable", "`claude auth status` returned unexpected output") from None

    def _judge(self, status: dict) -> Health:
        method = str(status.get("authMethod", ""))
        if status.get("apiKeySource") or "api_key" in method or "console" in method.lower():
            return Health(False, f"Refusing to run: Claude Code is using '{method}', which bills the API. "
                                 "Run `claude auth logout`, then `claude auth login` with your claude.ai account.", "billing")
        if status.get("apiProvider", "firstParty") != "firstParty":
            return Health(False, f"Refusing to run through provider {status.get('apiProvider')}", "billing")
        token_login = bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")) and "oauth" in method.lower()
        if not status.get("loggedIn"):
            return Health(False, "Claude login is missing or expired. Run `claude auth login` as the service user.", "auth")
        if method != "claude.ai" and not token_login:
            return Health(False, f"Unrecognized Claude login type '{method}'; refusing so nothing is billed by surprise.", "billing")
        return Health(True, f"signed in with claude.ai ({status.get('subscriptionType') or 'subscription'})")

    async def health(self, fresh: bool = False) -> Health:
        now = time.time()
        if self._blocked:
            if now < self._blocked[1]:
                return self._blocked[0]
            self._blocked = None
        async with self._lock:
            if not fresh and self._auth and now - self._auth[0] < (120 if self._auth[1].ok else 20):
                return self._auth[1]
            try:
                health = self._judge(await self.auth_status())
            except ProviderError as exc:
                health = Health(False, str(exc), exc.kind)
            self._auth = (time.time(), health)
            return health

    async def models(self) -> list[ModelInfo]:
        caps = {TEXT, TOOLS, VISION, STRUCTURED, STREAMING}
        # The CLI has no model listing. Aliases track the newest model; the window is a safe floor.
        return [ModelInfo("claude", m, set(caps), f"Claude {m.title()}", 200_000) for m in dict.fromkeys([*self.cfg.get("claude.models"), *(self.cfg.get("anthropic.models") if self.name == "anthropic" else [])])]

    # Execution
    def _command(self, req: AgentRequest, run_dir: Path) -> list[str]:
        cmd = [
            self.binary() or "claude", "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
            "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
            "--permission-mode", "dontAsk", "--permission-prompts", "none",
            # Without "off", a resumed session keeps its first system prompt and misses new skills and settings.
            "--system-prompt-file", str(run_dir / "system.md"), "--system-prompt-snapshot", "off",
        ]
        # Claude Code's own shell and file tools stay off. Host access goes through
        # Castellan's tools, so every provider shares one audit trail.
        native = list(NATIVE_WEB) if req.tools and req.tools.has_group("web") and self.cfg.get("claude.native_web") else []
        cmd += ["--tools", ",".join(native)]
        if req.messages[-1].get("images"):
            cmd += ["--input-format", "stream-json"]
        allowed = list(native)
        if req.tools:
            cmd += ["--mcp-config", str(run_dir / "mcp.json")]
            allowed.append("mcp__castellan")
        if allowed:
            cmd += ["--allowedTools", ",".join(allowed)]
        if req.model and req.model != "default":
            cmd += ["--model", req.model]
        if effort := req.effort or self.cfg.get("claude.effort"):
            cmd += ["--effort", effort]
        if req.schema:
            cmd += ["--json-schema", json.dumps(req.schema)]
        if req.session_id:
            cmd += ["--resume", req.session_id]
        return cmd

    @staticmethod
    def _prompt(req: AgentRequest) -> str:
        if req.session_id and req.prompt_if_resumed:
            return req.prompt_if_resumed
        if len(req.messages) == 1:
            return req.messages[0]["content"]
        history = "\n\n".join(f"[{m['role']}]\n{m['content']}" for m in req.messages[:-1])
        return f"<conversation_so_far>\n{history}\n</conversation_so_far>\n\n{req.messages[-1]['content']}"

    def _stdin(self, req: AgentRequest) -> bytes:
        text, images = self._prompt(req), req.messages[-1].get("images")
        if not images:
            return text.encode()
        blocks = [{"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}} for mime, b64 in images]
        message = {"type": "user", "message": {"role": "user", "content": [*blocks, {"type": "text", "text": text}]}}
        return (json.dumps(message) + "\n").encode()

    async def run_agent(self, req: AgentRequest) -> AgentResult:
        health = await self.health()
        if not health.ok:
            raise ProviderError(health.kind or "unavailable", health.detail, health.reset_at)
        with tempfile.TemporaryDirectory(dir=self.cfg.dir("run"), prefix="claude-") as tmp:  # mode 0700
            run_dir = Path(tmp)
            (run_dir / "system.md").write_text(req.system or "You are a helpful assistant.")
            if req.tools:
                url, token = req.tools.mcp_endpoint()
                (run_dir / "mcp.json").write_text(json.dumps({"mcpServers": {"castellan": {
                    "type": "http", "url": url, "headers": {"Authorization": f"Bearer {token}"}}}}))
            try:
                return await self._run(req, run_dir)
            except ProviderError as exc:
                if req.session_id and "No conversation found" in str(exc):
                    log.event(logger, "session is gone, starting a new one", session=req.session_id)
                    req.session_id = None
                    return await self._run(req, run_dir)
                if exc.kind == "auth":
                    self._auth = None
                if exc.kind in ("rate_limited", "billing"):
                    # Without a documented reset time the state says so; we only decide when to ask again.
                    self._blocked = (Health(False, str(exc), exc.kind, exc.reset_at), exc.reset_at or time.time() + self.cfg.get("queue.retry_unknown_reset_s") - 5)
                raise

    async def _run(self, req: AgentRequest, run_dir: Path) -> AgentResult:
        proc = await asyncio.create_subprocess_exec(
            *self._command(req, run_dir), cwd=self.cfg.workspace, env=self.env(), limit=64 * 1024 * 1024,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        stderr = asyncio.create_task(proc.stderr.read())
        try:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.write(self._stdin(req))
                await proc.stdin.drain()
            proc.stdin.close()
            result = await self._read(proc, req)
            await asyncio.wait_for(proc.wait(), 60)
            if result is None:
                detail = (await stderr).decode(errors="replace").strip()[-1500:]
                raise ProviderError(classify_error(None, detail), detail or f"claude exited with code {proc.returncode}")
            return result
        finally:
            await self._stop(proc)
            stderr.cancel()

    @staticmethod
    async def _stop(proc: asyncio.subprocess.Process) -> None:
        for sig, wait in ((signal.SIGTERM, 8), (signal.SIGKILL, 5)):
            if proc.returncode is not None:
                return
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, sig)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), wait)

    async def _read(self, proc, req: AgentRequest) -> AgentResult | None:
        error_category: str | None = None
        final: AgentResult | None = None
        async for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            kind = msg.get("type")
            nested = msg.get("parent_tool_use_id")
            if kind == "system" and msg.get("subtype") == "init":
                self._check_source(msg.get("apiKeySource") or "none")
                if msg.get("session_id"):
                    req.on_event("session", msg["session_id"])
                if req.tools and not any(s.get("name") == "castellan" and s.get("status") in ("connected", "pending")
                                         for s in msg.get("mcp_servers", [])):
                    raise ProviderError("failed", f"Claude Code could not reach Castellan's tools: {msg.get('mcp_servers')}")
            elif kind == "system" and msg.get("subtype") == "api_retry":
                req.on_event("retry", {"attempt": msg.get("attempt"), "error": msg.get("error")})
            elif kind == "stream_event" and not nested:
                delta = msg.get("event", {}).get("delta", {})
                if delta.get("type") == "text_delta":
                    req.on_event("delta", delta["text"])
            elif kind == "assistant" and not nested:
                error_category = msg.get("error") or error_category
                blocks = msg.get("message", {}).get("content", [])
                text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                if text and not msg.get("error"):
                    req.on_event("message_end", text)
                for block in blocks:
                    if block.get("type") == "tool_use" and block.get("name") in NATIVE_WEB and req.tools:
                        req.tools.note_external(block["name"], block.get("input", {}))
            elif kind == "rate_limit_event":
                self._check_limits(msg.get("rate_limit_info", {}))
            elif kind == "result":
                text = msg.get("result") or ""
                if msg.get("is_error") or msg.get("subtype", "success") != "success":
                    text = text or "; ".join(msg.get("errors", [])) or msg.get("subtype", "error")
                    category = classify_error(error_category, text)
                    error = ProviderError(category, text, self._reset_at() if category == "rate_limited" else None)
                    error.spent = self._cost(msg)
                    raise error
                usage = msg.get("usage", {})
                final = AgentResult(
                    text=text, structured=msg.get("structured_output"), session_id=msg.get("session_id"),
                    input_tokens=sum(usage.get(k) or 0 for k in (
                        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
                    output_tokens=usage.get("output_tokens"), cost_usd=self._cost(msg))
                if req.schema and final.structured is None:
                    raise ProviderError("failed", "Claude returned no structured output")
        return final

    def _check_source(self, source: str) -> None:
        if source != "none":
            raise ProviderError("billing", f"Claude Code reported API key source '{source}'. Run stopped before billing.")

    def _cost(self, msg: dict) -> float | None:
        """On a subscription the reported cost is an API-price estimate, not a bill, so it is dropped."""
        return None

    def _reset_at(self) -> float | None:
        reset = self.limits.get("resetsAt")
        return float(reset) if reset and reset > time.time() else None

    def _check_limits(self, info: dict) -> None:
        self.limits = {**info, "seen": time.time()}
        if self.cfg.get("claude.allow_usage_credits"):
            return
        reset = self._reset_at()
        if info.get("isUsingOverage"):
            raise ProviderError("rate_limited", "Plan limit reached. Stopped instead of spending paid usage credits.", reset)
        credits_on = info.get("overageEnabled") or info.get("overageStatus") in ("allowed", "allowed_warning")
        used = info.get("utilization") or 0
        used = used / 100 if used > 1.5 else used
        if credits_on and used >= self.cfg.get("claude.stop_at_utilization"):
            raise ProviderError("rate_limited", "Plan limit almost reached and usage credits are on. Waiting for the reset.", reset)

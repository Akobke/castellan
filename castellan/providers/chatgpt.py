"""OpenAI models through the official Codex CLI and the owner's own ChatGPT plan.

The same rules as for Claude apply:
  1. The child environment is an allowlist, so OPENAI_API_KEY and CODEX_API_KEY never reach the CLI.
  2. Codex must report a ChatGPT sign-in before any run. An API key sign-in is refused, because it is billed per use.
  3. When the plan's included use is spent, Codex can go on with credits you bought. Runs stop before that unless the owner allowed it.
  4. Codex's own shell and file tools are off and its sandbox is read-only. Castellan's tools are used, so permissions and logs are the same for all models.

Castellan never reads, stores or forwards ChatGPT credentials. The CLI manages them.
Account, models and limits come from `codex app-server`, the interface OpenAI documents for other programs.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from .. import log
from .base import STREAMING, STRUCTURED, TEXT, TOOLS, VISION, AgentRequest, AgentResult, Health, ModelInfo, ProviderError, parse_json
from .cli import CliProvider

logger = log.get("chatgpt")

# Built-in abilities that would bypass Castellan's permissions and logs.
OFF = ("shell_tool", "unified_exec", "apps", "plugins", "multi_agent", "browser_use", "browser_use_external", "computer_use", "in_app_browser",
       "image_generation", "view_image", "goals", "hooks", "tool_suggest", "workspace_dependencies", "skill_mcp_dependency_install")
FORBIDDEN = ("command_execution", "file_change")
SESSION = "chatgpt:"  # marks stored sessions, so that they are never handed to another provider


def classify_error(text: str) -> str:
    low = text.lower()
    if re.search(r"usage limit|rate limit|quota|out of credits|\b429\b", low):
        return "rate_limited"
    if re.search(r"\b401\b|unauthorized|not logged in|sign(ed)? in again|log ?in again|session has (expired|ended)|refresh token|token_expired", low):
        return "auth"
    if re.search(r"context window|context length|too long", low):
        return "context"
    if re.search(r"model.{0,60}(not supported|not found|does not exist|not available)", low):
        return "capability"
    if re.search(r"error sending request|connection (error|refused|reset|failed)|dns|network|stream disconnected", low):
        return "network"
    if re.search(r"\b5\d\d\b|overloaded|at capacity|high demand|timed? ?out", low):
        return "unavailable"
    return "failed"


def strict_schema(schema: dict) -> dict:
    """OpenAI's strict form: every property is required and nothing else is allowed. Optional ones may be null instead."""
    if not isinstance(schema, dict):
        return schema
    out = {k: strict_schema(v) if k == "items" else v for k, v in schema.items()}
    if "properties" in schema:
        needed = schema.get("required", [])
        out["properties"] = {k: strict_schema(v) if k in needed else {"anyOf": [strict_schema(v), {"type": "null"}]} for k, v in schema["properties"].items()}
        out |= {"required": list(schema["properties"]), "additionalProperties": False}
    return out


def drop_nulls(value, schema: dict):
    """Undo what strict_schema added: an optional property that is null was left out."""
    if isinstance(value, dict) and "properties" in schema:
        needed = schema.get("required", [])
        return {k: drop_nulls(v, schema["properties"].get(k, {})) for k, v in value.items() if v is not None or k in needed}
    if isinstance(value, list):
        return [drop_nulls(v, schema.get("items", {})) for v in value]
    return value


class ChatGPTProvider(CliProvider):
    name = "chatgpt"
    default_command = "codex"
    keeps_sessions = True
    login_args = ("login", "--device-auth")
    login_hosts = ("auth.openai.com",)

    def __init__(self, cfg):
        super().__init__(cfg)
        self._state: tuple[float, dict] | None = None
        self._blocked_until = 0.0
        self._lock = asyncio.Lock()

    def env(self) -> dict[str, str]:
        env = super().env()
        if folder := os.environ.get("CODEX_HOME"):
            env["CODEX_HOME"] = folder
        return env

    def forget(self) -> None:
        self._state, self._blocked_until = None, 0.0

    # Account, models and limits
    async def _ask(self) -> dict:
        """One short conversation with `codex app-server`: account, limits, models."""
        binary = self.binary()
        if not binary:
            raise ProviderError("disabled", "Codex CLI is not installed. See https://learn.chatgpt.com/docs/codex/cli")
        proc = await asyncio.create_subprocess_exec(binary, "app-server", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                    env=self.env(), limit=16 * 1024 * 1024, start_new_session=True)

        async def call(ident: int, method: str, params: dict) -> dict:
            proc.stdin.write((json.dumps({"id": ident, "method": method, "params": params}) + "\n").encode())
            await proc.stdin.drain()
            while line := await proc.stdout.readline():
                with contextlib.suppress(ValueError):
                    reply = json.loads(line)
                    if reply.get("id") == ident and "method" not in reply:
                        return reply.get("result") or {"error": reply.get("error", {}).get("message", "")}
            raise ProviderError("unavailable", "Codex stopped while its account was read")

        try:
            async with asyncio.timeout(30):
                await call(0, "initialize", {"clientInfo": {"name": "castellan", "version": "1"}})
                proc.stdin.write(b'{"method":"initialized"}\n')
                account = (await call(1, "account/read", {"refreshToken": False})).get("account")
                state = {"account": {k: account.get(k) for k in ("type", "planType")} if account else None, "limits": {}, "models": []}  # the address is not kept
                if account and account.get("type") == "chatgpt":
                    limits = await call(2, "account/rateLimits/read", {})
                    if problem := limits.get("error"):
                        if classify_error(problem) == "auth":
                            state["account"] = None
                    else:
                        state["limits"] = limits
                    state["models"] = (await call(3, "model/list", {})).get("data") or []
                return state
        except TimeoutError:
            raise ProviderError("unavailable", "Codex did not answer within 30 seconds") from None
        except (BrokenPipeError, ConnectionResetError):
            raise ProviderError("unavailable", "Codex could not be started") from None
        finally:
            await self._stop(proc)

    async def _read(self, max_age: float) -> dict:
        async with self._lock:
            if not self._state or time.time() - self._state[0] > max_age:
                self._state = (time.time(), await self._ask())
            return self._state[1]

    def _windows(self, state: dict) -> list[dict]:
        found = state["limits"].get("rateLimits") or {}
        return [w for w in (found.get("primary"), found.get("secondary")) if w]

    def _judge(self, state: dict) -> Health:
        account = state["account"]
        if not account:
            return Health(False, "Not signed in to ChatGPT. Use /login in Discord or the Models page.", "auth")
        plan = str(account.get("planType") or "")
        if account["type"] != "chatgpt":
            return Health(False, "Refusing to run: Codex is signed in with something other than a ChatGPT plan, which is billed per use. Use /login to sign in with ChatGPT.", "billing")
        allow = self.cfg.get("chatgpt.allow_credits")
        if plan.endswith("usage_based") and not allow:
            return Health(False, "Refusing to run: this ChatGPT workspace pays per use. Turn on chatgpt.allow_credits if you want that.", "billing")
        limits, windows = state["limits"], self._windows(state)
        credits = ((limits.get("rateLimits") or {}).get("credits") or {})
        paid = credits.get("hasCredits") or credits.get("unlimited")
        edge = self.cfg.get("chatgpt.stop_at_utilization") * 100 if paid and not allow else 100
        full = [w for w in windows if (w.get("usedPercent") or 0) >= edge]
        spent = limits.get("ordinaryUsageAllowed") is False or bool(full)
        if spent and not (allow and paid):
            now = time.time()
            resets = [w["resetsAt"] for w in full if (w.get("resetsAt") or 0) > now]
            detail = "The plan's included use is spent. Waiting instead of using paid credits." if paid else "The ChatGPT plan's usage limit is reached."
            return Health(False, detail, "rate_limited", float(max(resets)) if resets else None)
        return Health(True, f"signed in with ChatGPT ({plan or 'plan'})")

    async def health(self, fresh: bool = False) -> Health:
        if self._blocked_until > time.time():
            return Health(False, "The ChatGPT plan's usage limit is reached.", "rate_limited")
        try:
            return self._judge(await self._read(0 if fresh else 120))
        except ProviderError as exc:
            return Health(False, str(exc), exc.kind)

    async def models(self) -> list[ModelInfo]:
        def info(ident: str, label: str, inputs: list) -> ModelInfo:
            caps = {TEXT, TOOLS, STRUCTURED, STREAMING} | ({VISION} if "image" in inputs else set())
            return ModelInfo("chatgpt", ident, caps, label, 200_000)  # a safe floor; Codex manages its own context

        listed = [m for m in (await self._read(3600))["models"] if not m.get("hidden")]
        default = next((m for m in listed if m.get("isDefault")), None)
        return [info("default", "ChatGPT", (default or {}).get("inputModalities") or ["image"])] + [
            info(m["id"], m.get("displayName") or m["id"], m.get("inputModalities") or []) for m in listed]

    def plan_usage(self) -> list[dict]:
        if not self._state:
            return []
        seen, state = self._state
        name = lambda m: "" if not m else f"{m // 1440}-day" if m >= 1440 else f"{m // 60}-hour" if m >= 60 else f"{m}-minute"  # noqa: E731
        return [{"window": name(w.get("windowDurationMins")), "percent": w.get("usedPercent"), "resets_at": w.get("resetsAt"), "seen": seen} for w in self._windows(state)]

    # Execution
    def _command(self, req: AgentRequest, run_dir: Path) -> list[str]:
        quoted = json.dumps  # a JSON string is a valid TOML string
        config = {
            "sandbox_mode": '"read-only"', "approval_policy": '"never"', "model_instructions_file": quoted(str(run_dir / "system.md")),
            "project_doc_max_bytes": "0", "history.persistence": '"none"', "check_for_update_on_startup": "false",
            "skills.bundled.enabled": "false", "skills.include_instructions": "false", "tool_output_token_limit": "40000",
        }
        cmd = [self.binary() or "codex", "exec"]
        cmd += ["resume"] if req.session_id else ["--no-subagents", "--color", "never"]
        cmd += ["--json", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check"]
        web = req.tools and req.tools.has_group("web") and self.cfg.get("chatgpt.native_web")
        cmd += ["--web-search", "live" if web else "disabled"]
        for feature in OFF:
            cmd += ["--disable", feature]
        if req.tools:
            url, _ = req.tools.mcp_endpoint()
            # "approve" only means that Codex does not ask as well: every call is checked by Castellan itself.
            config["mcp_servers.castellan"] = (f'{{url={quoted(url)},bearer_token_env_var="CASTELLAN_RUN_TOKEN",required=true,'
                                               'default_tools_approval_mode="approve",startup_timeout_sec=30,tool_timeout_sec=86400}')
        if req.model and req.model != "default":
            cmd += ["-m", req.model]
        if effort := self._effort(req):
            cmd += ["--effort", effort] if not req.session_id else []
            config["model_reasoning_effort"] = quoted(effort)
        for key, value in config.items():
            cmd += ["-c", f"{key}={value}"]
        if req.schema:
            cmd += ["--output-schema", str(run_dir / "schema.json")]
        for i, _ in enumerate(req.messages[-1].get("images") or []):
            cmd += ["--image", str(run_dir / f"image{i}")]
        if req.session_id:
            cmd.append(req.session_id.removeprefix(SESSION))
        return [*cmd, "-"]

    def _effort(self, req: AgentRequest) -> str:
        wanted = self.cfg.get("chatgpt.effort") or req.effort
        listed = self._state[1]["models"] if self._state else []
        model = next((m for m in listed if m["id"] == req.model or (req.model in ("", "default") and m.get("isDefault"))), None)
        offered = [e.get("reasoningEffort") for e in (model or {}).get("supportedReasoningEfforts") or []]
        return wanted if not offered or wanted in offered else ""

    async def run_agent(self, req: AgentRequest) -> AgentResult:
        health = await self.health()
        if not health.ok:
            raise ProviderError(health.kind or "unavailable", health.detail, health.reset_at)
        with tempfile.TemporaryDirectory(dir=self.cfg.dir("run"), prefix="codex-") as tmp:  # mode 0700
            run_dir = Path(tmp)
            system = req.system or "You are a helpful assistant."
            if req.tools:  # newer models reach tools only from inside `exec`, and are not told their names
                system += ("\n\n# Reaching your tools\nThe tools named in these instructions belong to the server `castellan`. If one is not offered directly, call it from `exec` "
                           "as `await tools.mcp__castellan__<name>({...})`; `ALL_TOOLS` describes each one. `apply_patch` is switched off here. Available: "
                           + ", ".join(t.name for t in req.tools.tools) + ".")
            (run_dir / "system.md").write_text(system)
            if req.schema:
                (run_dir / "schema.json").write_text(json.dumps(strict_schema(req.schema)))
            for i, (_, data) in enumerate(req.messages[-1].get("images") or []):
                (run_dir / f"image{i}").write_bytes(base64.b64decode(data))
            try:
                return await self._run(req, run_dir)
            except ProviderError as exc:
                if req.session_id and "no rollout found" in str(exc):
                    log.event(logger, "session is gone, starting a new one", session=req.session_id)
                    req.session_id = None
                    return await self._run(req, run_dir)
                if exc.kind == "auth":
                    self._state = None
                if exc.kind == "rate_limited" and not exc.reset_at:
                    now = await self.health(fresh=True)  # the account knows when the limit resets
                    exc.reset_at = now.reset_at
                    if now.ok:  # not visible in the account's numbers, so ask again later
                        self._blocked_until = time.time() + self.cfg.get("queue.retry_unknown_reset_s") - 5
                raise

    async def _run(self, req: AgentRequest, run_dir: Path) -> AgentResult:
        folder = self.cfg.dir("run") / "codex-empty"  # nothing to find or change here
        folder.mkdir(exist_ok=True)
        env = self.env()
        if req.tools:
            env["CASTELLAN_RUN_TOKEN"] = req.tools.mcp_endpoint()[1]
        proc = await asyncio.create_subprocess_exec(
            *self._command(req, run_dir), cwd=folder, env=env, limit=64 * 1024 * 1024, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
        stderr, stopped = asyncio.create_task(proc.stderr.read()), []
        watch = asyncio.create_task(self._watch(proc, stopped))
        try:
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                proc.stdin.write(self._prompt(req).encode())
                await proc.stdin.drain()
            proc.stdin.close()
            result = await self._events(proc, req)
            if stopped:
                raise stopped[0]
            await asyncio.wait_for(proc.wait(), 60)
            if result is None:
                lines = [ln for ln in (await stderr).decode(errors="replace").splitlines() if ln.strip() and not ln.startswith("Warning:")]
                detail = "\n".join(lines)[-1500:]
                raise ProviderError(classify_error(detail), detail or f"codex exited with code {proc.returncode}")
            return result
        finally:
            watch.cancel()
            await self._stop(proc)
            stderr.cancel()

    async def _watch(self, proc, stopped: list) -> None:
        """During long runs: stop before purchased credits would be spent."""
        while not self.cfg.get("chatgpt.allow_credits"):
            await asyncio.sleep(120)
            health = await self.health(fresh=True)
            if health.kind in ("rate_limited", "billing"):
                stopped.append(ProviderError(health.kind, health.detail, health.reset_at))
                return await self._stop(proc)

    async def _events(self, proc, req: AgentRequest) -> AgentResult | None:
        text, usage, session, done = "", {}, None, False
        async for raw in proc.stdout:
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            kind, item = msg.get("type"), msg.get("item") or {}
            if kind == "thread.started":
                session = SESSION + msg["thread_id"]
                req.on_event("session", session)
            elif item.get("type") in FORBIDDEN:
                raise ProviderError("failed", "Codex tried to use its own shell or file tools, which are switched off. The run was stopped.")
            elif kind == "item.completed" and item.get("type") == "agent_message":
                text = item.get("text") or ""
                req.on_event("delta", text)  # Codex reports whole messages, not single words
                req.on_event("message_end", text)
            elif kind == "item.completed" and item.get("type") == "web_search" and req.tools:
                req.tools.note_external("web_search", {"query": item.get("query", "")})
            elif kind == "turn.completed":
                usage, done = msg.get("usage") or {}, True
            elif kind == "turn.failed":
                problem = (msg.get("error") or {}).get("message") or "Codex reported an error"
                raise ProviderError(classify_error(problem), problem[:1500])
        if not done:
            return None
        structured = None
        if req.schema:
            try:
                structured = drop_nulls(parse_json(text), req.schema)
            except ValueError:
                raise ProviderError("failed", "ChatGPT returned no structured output") from None
        return AgentResult(text=text, structured=structured, session_id=session, input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"))

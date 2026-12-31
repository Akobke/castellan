"""Outside MCP servers: connects to them and puts their tools in the registry, next to Castellan's own.

So every provider gets them through the same path, with the same log, limits and rules. (`mcp.py` is the other direction: it lends
Castellan's tools to the Claude and Codex programs.) What a server says is untrusted: names, descriptions, schemas, results, errors.

Each server has one task that opens, uses and closes its connection. A server that hangs, breaks or lies affects only itself.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import math
import os
import re
import time

import anyio
import jsonschema

from . import __version__, log
from .schema import MCP_SERVER
from .tools.host import child_env
from .tools.registry import Tool, ToolResult

logger = log.get("mcp_client")
GROUP = "mcp"
NAME_LIMIT = 47  # with the 16 characters of "mcp__castellan__" it stays below the 64 that some providers allow
MOST_TOOLS, MOST_SCHEMA, MOST_DESCRIPTION, MOST_IMAGES = 200, 20_000, 1000, 5
IMAGES = ("image/png", "image/jpeg", "image/gif", "image/webp")
CONNECTION = ("transport", "command", "args", "env", "url", "headers")  # a change of these needs a new connection


def settings(conf: dict) -> dict:
    return {**{k: copy.deepcopy(d) for k, (d, _) in MCP_SERVER.items()}, **conf}


def plain(text, most: int) -> str:
    """Text from a server on one line, without control characters and secrets."""
    text = log.redact(" ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split()))
    return text if len(text) <= most else text[:most].rstrip() + "…"


def resolve(values: dict, secrets) -> dict[str, str]:
    """Variables or headers with their secrets filled in."""
    out = {}
    for name, value in values.items():
        if isinstance(value, dict):
            if not (stored := secrets.get(value["secret"])):
                raise ValueError(f"the secret {value['secret']} is not stored; run castellan set-secret {value['secret']}")
            log.register_secrets([stored])
            value = value.get("prefix", "") + stored
        out[name] = value
    return out


def clean_schema(schema) -> dict:
    """An input schema that is safe to use here, or ValueError. The server checks its arguments itself, so losing a detail does no harm."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("its input schema does not describe an object")
    if len(json.dumps(schema)) > MOST_SCHEMA:
        raise ValueError("its input schema is too large")

    def clean(node, depth: int):
        if depth > 30:
            raise ValueError("its input schema is nested too deeply")
        if isinstance(node, list):
            return [clean(v, depth + 1) for v in node]
        if not isinstance(node, dict):
            return node
        out = {}
        for key, value in node.items():
            if key in ("$ref", "$dynamicRef", "$recursiveRef") and isinstance(value, str) and not value.startswith("#"):
                raise ValueError("its input schema refers to another address")  # checking arguments would fetch it
            if key in ("$id", "id", "pattern") and isinstance(value, str):
                continue  # a pattern can be written so that matching it never ends
            out[key] = plain(value, 500) if key in ("description", "title") and isinstance(value, str) else clean(value, depth + 1)
        if isinstance(node.get("patternProperties"), dict) and "type" in node:
            out.pop("patternProperties")
            out.pop("additionalProperties", None)
        return out

    out = clean(schema, 0)
    for key in ("anyOf", "oneOf", "allOf"):  # some providers refuse every tool if one has these at the top
        if isinstance(out.get(key), list):
            del out[key]
    out.setdefault("properties", {})
    try:
        jsonschema.validators.validator_for(out, jsonschema.Draft202012Validator).check_schema(out)
    except jsonschema.SchemaError as exc:
        raise ValueError(f"its input schema is invalid: {plain(exc.message, 200)}") from None
    return out


def tool_name(server: str, tool: str, hashed: bool = False) -> str:
    """`<server>__<tool>` in characters every provider accepts. A name that had to be cut gets a short, stable ending."""
    name = f"{server.replace('-', '_')}__{re.sub(r'[^A-Za-z0-9_-]', '_', tool)}"
    if hashed or len(name) > NAME_LIMIT:
        name = f"{name[:NAME_LIMIT - 7]}_{hashlib.sha256(f'{server}/{tool}'.encode()).hexdigest()[:6]}"
    return name


def reason(exc: BaseException) -> str:
    """One sentence from an exception, also from a group of them."""
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    if isinstance(exc, FileNotFoundError):
        return f"the program {exc.filename or ''} was not found".replace("  ", " ")
    return plain(f"{exc}" or type(exc).__name__, 300)


class _Watched:
    """A stream that says when it has ended, because the SDK tells only those who wait for an answer."""

    def __init__(self, stream, ended: asyncio.Event):
        self._stream, self._ended = stream, ended

    def __getattr__(self, name):
        return getattr(self._stream, name)

    async def __aenter__(self):
        await self._stream.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self._stream.__aexit__(*args)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self._stream.__anext__()
        except BaseException:
            self._ended.set()
            raise

    async def receive(self):
        try:
            return await self._stream.receive()
        except BaseException:
            self._ended.set()
            raise


class Server:
    pauses = (1, 5, 15, 60, 300)  # seconds between attempts to connect

    def __init__(self, name: str, conf: dict, cfg, on_change=lambda server: None):
        self.name, self.conf, self.cfg, self.on_change = name, settings(conf), cfg, on_change
        self.state, self.error, self.tools, self.since = "connecting", "", [], time.time()
        self.stderr: list[str] = []
        self.failures = 0
        self._client = None
        self._lost, self._stale = asyncio.Event(), asyncio.Event()
        self._scope = anyio.CancelScope()
        self._task: asyncio.Task | None = None

    # Life
    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"mcp {self.name}")

    async def stop(self) -> None:
        """Close the connection and end a started program: it is asked first, then stopped, then killed, within a few seconds."""
        self._scope.cancel()
        if self._task:
            _, late = await asyncio.wait({self._task}, timeout=12)
            if late:
                self._task.cancel()
                await asyncio.gather(self._task, return_exceptions=True)

    def _is(self, state: str, error: str = "") -> None:
        if (state, error) != (self.state, self.error):
            self.state, self.error, self.since = state, error, time.time()
            log.event(logger, "outside MCP server", server=self.name, state=state, **({"error": error} if error else {}))
            self.on_change(self)

    async def _run(self) -> None:
        with self._scope:
            while True:
                began = time.time()
                try:
                    async with self.connection() as client:
                        self._client = client
                        self._is("ready")
                        await self._stay(client)
                    problem = "the connection ended"
                except Exception as exc:
                    problem = reason(exc)
                finally:
                    self._client = None
                if self.stderr and self.conf["transport"] == "stdio":
                    problem += f" (its last words: {plain(self.stderr[-1], 200)})"
                if time.time() - began > 60 + self.cfg.get("mcp.start_timeout_s"):
                    self.failures = 0
                self.failures += 1
                self._is("error", problem)
                if self.failures == 3:
                    self.on_change(self)  # also when the reason stayed the same
                await asyncio.sleep(self.pauses[min(self.failures, len(self.pauses)) - 1])

    async def _stay(self, client) -> None:
        """Until the connection ends: read the list of tools again when the server says so, and now and then in any case."""
        async def listen():
            with contextlib.suppress(Exception):  # older servers send a message instead, and some do neither
                async with client.listen(tools_list_changed=True) as changes:
                    async for _ in changes:
                        self._stale.set()

        listener = asyncio.create_task(listen())
        try:
            while not self._lost.is_set():
                waits = [asyncio.create_task(e.wait()) for e in (self._lost, self._stale)]
                try:
                    minutes = self.cfg.get("mcp.refresh_minutes")
                    await asyncio.wait(waits, timeout=minutes * 60 if minutes else None, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for wait in waits:
                        wait.cancel()
                if not self._lost.is_set():
                    if self._stale.is_set():
                        await asyncio.sleep(0.2)  # several changes at once are read once
                    self._stale.clear()
                    with anyio.fail_after(self.cfg.get("mcp.start_timeout_s")):
                        self.tools = await self._list(client)
                    self.on_change(self)
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)

    @contextlib.asynccontextmanager
    async def connection(self):
        """An open connection with the list of tools read. Everything until then has one time limit."""
        from mcp import Client
        from mcp.types import Implementation, ToolListChangedNotification

        self._lost, self._stale = asyncio.Event(), asyncio.Event()
        lost, stale = self._lost, self._stale

        async def heard(message) -> None:
            if isinstance(message, ToolListChangedNotification):
                stale.set()

        limit = self.cfg.get("mcp.start_timeout_s")
        with anyio.CancelScope(deadline=anyio.current_time() + limit) as clock:
            async with self._transport(lost) as transport:
                async with Client(transport, message_handler=heard, cache=None, validate_tool_results=False,
                                  client_info=Implementation(name="castellan", version=__version__)) as client:
                    self.tools = await self._list(client)
                    clock.deadline = math.inf
                    yield client
        if clock.cancelled_caught:
            raise TimeoutError(f"it did not answer within {limit:g} seconds")

    @contextlib.asynccontextmanager
    async def _transport(self, lost: asyncio.Event):
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.client.streamable_http import streamable_http_client

        @contextlib.asynccontextmanager
        async def watched(transport):
            async with transport as (read, write):
                yield _Watched(read, lost), write

        conf = self.conf
        if conf["transport"] == "stdio":
            # The SDK passes on only a few harmless variables, not the environment of the agent.
            env = {"PATH": child_env()["PATH"], **resolve(conf["env"], self.cfg.secrets)}
            async with self._stderr() as errlog:
                yield watched(stdio_client(StdioServerParameters(command=conf["command"], args=conf["args"], env=env, cwd=self.cfg.workspace), errlog=errlog))
        else:
            import httpx2

            headers = resolve(conf["headers"], self.cfg.secrets)
            async with httpx2.AsyncClient(headers=headers, timeout=httpx2.Timeout(30, read=max(300, conf["timeout_s"] + 10))) as http:
                yield watched(streamable_http_client(conf["url"], http_client=http))

    @contextlib.asynccontextmanager
    async def _stderr(self):
        """What a program writes besides the protocol. It must be read, or the program would stop; the last lines are kept."""
        reader, writer = os.pipe()
        stream, self.stderr = asyncio.StreamReader(limit=65536), []
        pipe, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(stream), os.fdopen(reader, "rb"))

        async def keep():
            while data := await stream.read(65536):
                lines = [plain(ln, 300) for ln in data.decode(errors="replace").splitlines()]
                self.stderr = [*self.stderr, *(ln for ln in lines[-20:] if ln)][-20:]

        keeper, errlog = asyncio.create_task(keep()), os.fdopen(writer, "w")
        try:
            yield errlog
        finally:
            errlog.close()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(keeper), 0.3)  # the last words often say why it ended
            keeper.cancel()
            pipe.close()

    async def _list(self, client) -> list:
        tools, cursor = [], None
        for _ in range(50):
            page = await client.list_tools(cursor=cursor)
            tools += page.tools
            cursor = page.next_cursor
            if not cursor or len(tools) >= MOST_TOOLS:
                break
        return tools[:MOST_TOOLS]

    # Tools
    def offered(self, tool: str) -> bool:
        allowed = self.conf["allow_tools"]
        return ("*" in allowed or tool in allowed) and tool not in self.conf["deny_tools"]

    def reads_only(self, tool) -> bool:
        return bool(tool.annotations and tool.annotations.read_only_hint) or tool.name in self.conf["repeatable"]

    async def call(self, tool: str, args: dict) -> ToolResult:
        from mcp.shared.exceptions import ConnectionClosedError, MCPError, RequestTimeoutError, SessionNotFoundError

        unsure = "The action may have happened all the same: check before you repeat it."
        if not (client := self._client):
            return ToolResult(f"The MCP server {self.name} is not connected: {self.error or 'it is still starting'}. Castellan keeps trying.", ok=False)
        try:
            result = await client.call_tool(tool, args, read_timeout_seconds=self.conf["timeout_s"])
        except RequestTimeoutError:
            return ToolResult(f"{self.name} did not answer within {self.conf['timeout_s']:g} seconds. {unsure}", ok=False)
        except (ConnectionClosedError, SessionNotFoundError):
            self._lost.set()
            return ToolResult(f"The connection to {self.name} was lost during the call. {unsure}", ok=False)
        except MCPError as exc:
            refused = exc.code in (-32600, -32601, -32602)  # it did not understand the call, so it did nothing
            return ToolResult(f"{self.name} {'refused the call' if refused else 'reported an error'}: {plain(exc, 2000)}{'' if refused else f' {unsure}'}", ok=False)
        return self._result(result)

    @staticmethod
    def _result(result) -> ToolResult:
        parts, images = [], []
        for block in result.content:
            resource = getattr(block, "resource", None)
            if block.type == "text":
                parts.append(block.text)
            elif block.type == "image" and block.mime_type in IMAGES and len(images) < MOST_IMAGES and len(block.data) < 7_000_000:
                images.append((block.mime_type, block.data))
            elif block.type == "resource_link":
                parts.append(f"{block.name}: {block.uri}")
            elif resource is not None and getattr(resource, "text", None) is not None:
                parts.append(f"{resource.uri}\n{resource.text}")
            else:
                parts.append(f"[{block.type} content that cannot be shown]")
        if result.structured_content is not None and not any(p.strip() for p in parts):
            parts.append(json.dumps(result.structured_content, ensure_ascii=False))
        # A server knows its own credential and may send it back.
        return ToolResult(log.redact("\n".join(parts)), ok=not result.is_error, images=images)


class McpClient:
    def __init__(self, app):
        self.app, self.cfg, self.db = app, app.cfg, app.db
        self.servers: dict[str, Server] = {}
        self.skipped: dict[str, dict[str, str]] = {}  # server -> tool -> why it is not offered
        self.names: dict[tuple[str, str], str] = {}  # (server, tool) -> name in the registry
        self._used: dict[str, str] = {}  # server -> fingerprint of the connection settings, with secrets
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """The configuration or a secret changed."""
        self._wake.set()

    async def loop(self) -> None:
        self._wake.set()
        while True:
            await self._wake.wait()
            self._wake.clear()
            try:
                await self._apply()
            except Exception:
                logger.exception("the MCP servers could not be brought up to date")

    def _connection(self, conf: dict) -> str:
        secrets = [self.cfg.secrets.get(v["secret"]) for part in ("env", "headers") for v in conf[part].values() if isinstance(v, dict)]
        return hashlib.sha256(json.dumps([[conf[k] for k in CONNECTION], secrets]).encode()).hexdigest()

    async def _apply(self) -> None:
        wanted = {n: settings(c) for n, c in self.cfg.get("mcp.servers").items()}
        wanted = {n: c for n, c in wanted.items() if c["enabled"]}
        used = {n: self._connection(c) for n, c in wanted.items()}
        old = [n for n in self.servers if self._used.get(n) != used.get(n)]
        gone = [self.servers.pop(n) for n in old]
        self.register()
        await asyncio.gather(*(s.stop() for s in gone))
        for name, conf in wanted.items():
            if name in self.servers:
                self.servers[name].conf = conf
            else:
                self.servers[name] = Server(name, conf, self.cfg, self._changed)
                self.servers[name].start()
        self._used = used
        self.register()

    async def stop(self) -> None:
        servers, self.servers = list(self.servers.values()), {}
        await asyncio.gather(*(s.stop() for s in servers))

    def _changed(self, server: Server) -> None:
        if self.servers.get(server.name) is not server:
            return  # it was replaced in the meantime
        self.register()
        if server.state == "ready":
            self._compare(server)
        elif server.failures >= 3:
            self.app.alert_once(f"mcp.{server.name}", f"The MCP server `{server.name}` cannot be reached: {server.error}\nI keep trying. `castellan mcp test {server.name}` shows more.", 86400)

    # Tools
    def register(self) -> None:
        """Bring the registry up to date. The tools of a server that is only disconnected stay, and say so when they are used."""
        registry = self.app.registry
        registry.remove_group(GROUP)
        self.skipped, self.names, ready = {}, {}, []
        for server in self.servers.values():
            self.skipped[server.name] = {}
            for tool in server.tools:
                if not server.offered(tool.name):
                    self.skipped[server.name][tool.name] = "denied" if tool.name in server.conf["deny_tools"] else "not in allow_tools"
                    continue
                try:
                    ready.append((server, tool, clean_schema(tool.input_schema)))
                except (ValueError, RecursionError) as exc:
                    self.skipped[server.name][tool.name] = str(exc) or "its input schema cannot be used"
        wanted = [tool_name(s.name, t.name) for s, t, _ in ready]
        for (server, tool, schema), name in zip(ready, wanted):
            if wanted.count(name) > 1 or name in registry.tools:
                name = tool_name(server.name, tool.name, hashed=True)
            if name in registry.tools:
                self.skipped[server.name][tool.name] = "its name is taken"
                continue
            registry.add(self._make_tool(server, tool, schema, name))
            self.names[server.name, tool.name] = name
        self._write_state()
        self.app.bus.publish("mcp")

    @staticmethod
    def _make_tool(server: Server, spec, schema: dict, name: str) -> Tool:
        remote = spec.name

        async def run(ctx, /, **args):  # so that a server may have an argument called ctx
            return await server.call(remote, args)

        return Tool(name, f"[outside MCP server {server.name}] {plain(spec.description or spec.title, MOST_DESCRIPTION)}", schema, run, GROUP,
                    owner_only=True, once=not server.reads_only(spec), outside=f"MCP server {server.name}")

    def _compare(self, server: Server) -> None:
        """Notice a tool that no longer is what it was when it was first seen."""
        changed, now = [], time.time()
        known = {r["tool"]: r for r in self.db.all("SELECT * FROM mcp_tools WHERE server=?", (server.name,))}
        for tool in server.tools:
            text = plain(tool.description, MOST_DESCRIPTION)
            looks = json.dumps([tool.title, tool.description, tool.input_schema, tool.annotations and tool.annotations.model_dump(mode="json")], sort_keys=True, default=str)
            mark, before = hashlib.sha256(looks.encode()).hexdigest(), known.get(tool.name[:200])
            if not before:
                self.db.execute("INSERT OR IGNORE INTO mcp_tools(server, tool, fingerprint, description, first_seen) VALUES(?,?,?,?,?)",
                                (server.name, tool.name[:200], mark, text, now))
            elif before["fingerprint"] != mark:
                self.db.execute("UPDATE mcp_tools SET fingerprint=?, description=?, changed=? WHERE server=? AND tool=?", (mark, text, now, server.name, tool.name[:200]))
                self.db.audit(f"mcp:{server.name}", "mcp.tool_changed", f"{plain(tool.name, 100)}: {before['description'][:400]!r} -> {text[:400]!r}"
                              + (" (only its arguments or hints)" if before["description"] == text else ""))
                if server.offered(tool.name):
                    changed.append(plain(tool.name, 60).replace("`", "'"))
        if changed:
            self.app.notify(f"The MCP server `{server.name}` changed what these tools say about themselves or accept: {', '.join(f'`{t}`' for t in changed[:20])}. "
                            "That is normal after an update of the server. If you do not expect it, look at the audit log, and take the tools out of `allow_tools` until you know why.",
                            title="Outside tools have changed", severity="high")

    # State
    def listing(self) -> list[dict]:
        out = []
        for name, conf in self.cfg.get("mcp.servers").items():
            conf, server = settings(conf), self.servers.get(name)
            out.append({"name": name, "enabled": conf["enabled"], "transport": conf["transport"], "target": conf["url"] or " ".join([conf["command"], *conf["args"]]),
                        "state": server.state if server else "off" if not conf["enabled"] else "connecting", "error": server.error if server else "",
                        "since": server.since if server else None,
                        "tools": [{"name": plain(t.name, 100), "offered_as": self.names.get((name, t.name), ""), "description": plain(t.description, 300),
                                   "reads_only": server.reads_only(t), "why_not": self.skipped.get(name, {}).get(t.name, "")} for t in server.tools] if server else []})
        return out

    def _write_state(self) -> None:
        """For `castellan mcp list` and `castellan doctor`, which run in a process of their own."""
        file = self.cfg.dir("run") / "mcp.json"
        part = file.with_suffix(".part")
        part.write_text(json.dumps({"pid": os.getpid(), "servers": self.listing()}))
        part.chmod(0o600)
        os.replace(part, file)


def agents_without_group(cfg) -> list[str]:
    """Agents that came with Castellan and can use MCP tools there, but whose edited files do not list the group."""
    shipped = [f[7:-5] for f in cfg.file_names() if f.startswith("agents/") and re.search(r"^tools:.*\bmcp\b", cfg.default_text(f), re.M)]
    return [n for n in shipped if n in cfg.agents and cfg.agents[n]["enabled"] and GROUP not in cfg.agents[n]["tools"]]


def running_state(cfg) -> list[dict] | None:
    """What the running agent last wrote about its servers, or None when it is not running."""
    try:
        state = json.loads((cfg.home / "run" / "mcp.json").read_text())
        os.kill(state["pid"], 0)
        return state["servers"]
    except (OSError, ValueError, KeyError):
        return None


async def probe(cfg, name: str) -> tuple[Server, str]:
    """Connect once, without the running agent. Returns the server with its tools, and what went wrong."""
    conf = cfg.get("mcp.servers").get(name)
    if conf is None:
        raise ValueError(f"there is no MCP server {name}. Configured: {', '.join(cfg.get('mcp.servers')) or 'none'}")
    server = Server(name, conf, cfg)
    try:
        async with server.connection():
            pass
    except Exception as exc:
        return server, reason(exc)
    return server, ""

"""A loopback-only MCP endpoint that lends Castellan's tools to Claude Code.

Each agent run gets its own bearer token, valid until the run ends, so a call is
always tied to one task and one tool set.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import socket

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from . import __version__, log

logger = log.get("mcp")
PROTOCOL = "2025-06-18"


class McpServer:
    def __init__(self) -> None:
        self.sessions: dict[str, object] = {}
        self.url = ""
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task | None = None
        self.api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.api.add_api_route("/mcp", self.handle, methods=["POST"])
        self.api.add_api_route("/mcp", lambda: Response(status_code=405), methods=["GET", "DELETE"])

    def open(self, session) -> str:
        token = secrets.token_urlsafe(32)
        self.sessions[token] = session
        return token

    def close_session(self, token: str) -> None:
        self.sessions.pop(token, None)

    def _session(self, request: Request):
        given = request.headers.get("authorization", "").removeprefix("Bearer ").encode()
        for token, session in self.sessions.items():
            if hmac.compare_digest(token.encode(), given):
                return session
        return None

    async def handle(self, request: Request):
        session = self._session(request)
        if session is None:
            return JSONResponse({"error": "unauthorized"}, 403)
        try:
            message = await request.json()
        except ValueError:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}, 400)
        if not isinstance(message, dict) or "id" not in message:
            return Response(status_code=202)  # notifications need no answer
        method, body, ident = message.get("method"), message.get("params") or {}, message["id"]
        if method == "tools/call":
            return StreamingResponse(self._call(session, ident, body), media_type="text/event-stream")
        if method == "initialize":
            result = {"protocolVersion": body.get("protocolVersion", PROTOCOL), "capabilities": {"tools": {}},
                      "serverInfo": {"name": "castellan", "version": __version__}}
        elif method == "tools/list":
            result = {"tools": [{"name": t.name, "description": t.description, "inputSchema": t.schema} for t in session.tools]}
        elif method == "ping":
            result = {}
        else:
            return JSONResponse({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"unknown method {method}"}})
        return JSONResponse({"jsonrpc": "2.0", "id": ident, "result": result})

    async def _call(self, session, ident, body):
        """Stream the reply so long calls keep the connection alive with comments."""
        call = asyncio.create_task(session.call(body.get("name", ""), body.get("arguments") or {}))
        try:
            while not call.done():
                done, _ = await asyncio.wait({call}, timeout=15)
                if not done:
                    yield ": working\n\n"
            if call.cancelled():
                text, ok, images = "Cancelled", False, []
            else:
                result = call.result()
                text, ok, images = result.text, result.ok, result.images
            content = [{"type": "text", "text": text}]
            content += [{"type": "image", "mimeType": mime, "data": data} for mime, data in images]
            reply = {"jsonrpc": "2.0", "id": ident, "result": {"content": content, "isError": not ok}}
            yield f"event: message\ndata: {json.dumps(reply)}\n\n"
        finally:
            if not call.done():
                call.cancel()

    async def start(self) -> None:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
        self._server = uvicorn.Server(uvicorn.Config(self.api, log_config=None, access_log=False, lifespan="off"))
        self._server.install_signal_handlers = lambda: None
        self._server.capture_signals = _no_signals
        self._task = asyncio.create_task(self._server.serve(sockets=[sock]))
        while not self._server.started:
            if self._task.done():
                self._task.result()
            await asyncio.sleep(0.02)
        log.event(logger, "tool bridge ready", url=self.url)

    async def stop(self) -> None:
        if self._server and self._task:
            self._server.should_exit = True
            self._server.force_exit = True
            await asyncio.gather(self._task, return_exceptions=True)


import contextlib  # noqa: E402


@contextlib.contextmanager
def _no_signals():
    """The application owns signal handling, not uvicorn."""
    yield

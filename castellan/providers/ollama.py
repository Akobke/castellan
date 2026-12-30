"""Local models through Ollama."""
from __future__ import annotations

import json
import re
import time

import httpx

from .base import (EMBED, STREAMING, STRUCTURED, TEXT, TOOLS, VISION, ChatProvider, ChatTurn, Health, ModelInfo,
                   ProviderError)

_CAPS = {"completion": {TEXT, STREAMING, STRUCTURED}, "tools": {TOOLS}, "vision": {VISION}, "embedding": {EMBED}}


def _size(text: str) -> float:
    match = re.match(r"([\d.]+)\s*([MBT])", text or "", re.I)
    return float(match[1]) * {"M": 0.001, "B": 1, "T": 1000}[match[2].upper()] if match else 0.0


class OllamaProvider(ChatProvider):
    name = "ollama"
    billing = "local"

    def __init__(self, cfg, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(900, connect=5), transport=transport)
        self._cache: tuple[float, list[ModelInfo]] = (0, [])

    def _url(self, path: str) -> str:
        return self.cfg.get("ollama.url").rstrip("/") + path

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            response = await self.http.request(method, self._url(path), **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderError("unavailable", f"Ollama is not reachable: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            raise ProviderError("unavailable" if response.status_code >= 500 else "failed",
                                f"Ollama {response.status_code}: {response.text[:300]}")
        return response.json()

    async def health(self) -> Health:
        try:
            version = (await self._request("GET", "/api/version", timeout=5))["version"]
            count = len(await self.models())
            return Health(count > 0, f"v{version}, {count} models" if count else "running, but no models are installed",
                          "" if count else "capability")
        except ProviderError as exc:
            return Health(False, str(exc), exc.kind)

    async def models(self) -> list[ModelInfo]:
        if time.time() - self._cache[0] < 60:
            return self._cache[1]
        found = []
        for item in (await self._request("GET", "/api/tags", timeout=10)).get("models", []):
            name, details = item["name"], item.get("details", {})
            declared, context = item.get("capabilities"), details.get("context_length")
            if declared is None or not context:  # older Ollama versions
                show = await self._request("POST", "/api/show", json={"model": name}, timeout=20)
                declared = declared or show.get("capabilities", ["completion"])
                context = context or next((v for k, v in show.get("model_info", {}).items() if k.endswith(".context_length")), None)
            caps = set().union(*(_CAPS.get(c, set()) for c in declared))
            # Ollama Cloud models run remotely and may be metered, so they count as paid.
            remote = bool(item.get("remote_host") or item.get("remote_model")) or name.endswith("cloud")
            found.append(ModelInfo("ollama", name, caps, name, context, paid=remote, size=_size(details.get("parameter_size", ""))))
        self._cache = (time.time(), found)
        return found

    def _num_ctx(self, model: ModelInfo) -> int:
        return min(model.context_window or 8192, int(self.cfg.get("ollama.num_ctx")))

    async def _model(self, model_id: str) -> ModelInfo:
        info = await super()._model(model_id)
        return ModelInfo(info.provider, info.id, info.capabilities, info.name, self._num_ctx(info), info.paid, info.size)

    async def chat(self, model, messages, tools, schema, on_delta) -> ChatTurn:
        wire = []
        for m in messages:
            item = {"role": m["role"], "content": m["content"] or ""}
            if m.get("images"):
                item["images"] = [b64 for _, b64 in m["images"]]
            if m.get("tool_calls"):
                item["tool_calls"] = [{"function": {"name": c["name"], "arguments": c["args"]}} for c in m["tool_calls"]]
            if m["role"] == "tool":
                item["tool_name"] = m["name"]
            wire.append(item)
        body = {"model": model.id, "messages": wire, "stream": True, "options": {"num_ctx": model.context_window}}
        if tools:
            body["tools"] = tools
        if schema:
            body["format"] = schema
        turn = ChatTurn("")
        try:
            async with self.http.stream("POST", self._url("/api/chat"), json=body) as response:
                if response.status_code >= 400:
                    text = (await response.aread()).decode(errors="replace")[:300]
                    raise ProviderError("unavailable" if response.status_code >= 500 else "failed", f"Ollama: {text}")
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if chunk.get("error"):
                        raise ProviderError("failed", f"Ollama: {chunk['error']}")
                    message = chunk.get("message", {})
                    if message.get("content"):
                        turn.text += message["content"]
                        on_delta(message["content"])
                    for call in message.get("tool_calls") or []:
                        fn = call["function"]
                        args = fn.get("arguments") or {}
                        turn.tool_calls.append({"id": f"call_{len(turn.tool_calls)}", "name": fn["name"],
                                                "args": json.loads(args) if isinstance(args, str) else args})
                    if chunk.get("done"):
                        turn.input_tokens = chunk.get("prompt_eval_count", 0)
                        turn.output_tokens = chunk.get("eval_count", 0)
        except httpx.HTTPError as exc:
            raise ProviderError("unavailable", f"Ollama connection failed: {type(exc).__name__}") from exc
        return turn

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        return (await self._request("POST", "/api/embed", json={"model": model, "input": texts}))["embeddings"]

    async def close(self) -> None:
        await self.http.aclose()

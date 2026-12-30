"""OpenRouter: opt-in, metered, and capped before each request."""
from __future__ import annotations

import base64
import datetime as dt
import fnmatch
import json
import time

import httpx

from .base import (IMAGE_GEN, STREAMING, STRUCTURED, TEXT, TOOLS, VISION, AgentResult, ChatProvider, ChatTurn, Health,
                   ModelInfo, ProviderError)


class OpenRouterProvider(ChatProvider):
    name = "openrouter"
    billing = "metered"

    def __init__(self, cfg, db, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg, self.db = cfg, db
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(600, connect=15), transport=transport)
        self._cache: tuple[float, list[ModelInfo]] = (0, [])
        self._reserved = 0.0
        self._unrecorded = 0.0  # spent by the current run but not yet in routing_history

    # Budget
    def spent(self) -> dict[str, float]:
        now = dt.datetime.now(dt.timezone.utc)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        query = "SELECT COALESCE(SUM(cost_usd),0) FROM routing_history WHERE billing='metered' AND provider='openrouter' AND created>=?"
        return {"day": self.db.scalar(query, (day.timestamp(),)),
                "month": self.db.scalar(query, (day.replace(day=1).timestamp(),))}

    def model_allowed(self, model: ModelInfo) -> str:
        """Empty string if policy permits the model, else the reason it does not."""
        if any(fnmatch.fnmatch(model.id, p) for p in self.cfg.get("openrouter.blocked_models")):
            return "blocked by openrouter.blocked_models"
        if model.paid and not any(fnmatch.fnmatch(model.id, p) for p in self.cfg.get("openrouter.allowed_models")):
            return "paid model not listed in openrouter.allowed_models"
        return ""

    def _reserve(self, model: ModelInfo, estimate: float) -> float:
        if not self.cfg.get("openrouter.enabled"):
            raise ProviderError("billing", "OpenRouter is disabled")
        reason = self.model_allowed(model)
        if reason:
            raise ProviderError("billing", f"{model.id}: {reason}")
        if model.paid:
            spent, pending = self.spent(), self._reserved + self._unrecorded
            for period, key in (("day", "daily_limit_usd"), ("month", "monthly_limit_usd")):
                limit = self.cfg.get(f"openrouter.{key}")
                if spent[period] + pending + estimate > limit:
                    raise ProviderError("billing", f"OpenRouter {key} of ${limit:.2f} would be exceeded "
                                                   f"(spent ${spent[period]:.4f}, this call up to ${estimate:.4f})")
            self._reserved += estimate
            return estimate
        return 0.0

    def settled(self, cost: float | None) -> None:
        """The gateway calls this once a run's cost is stored in routing_history."""
        self._unrecorded = max(0.0, self._unrecorded - (cost or 0.0))

    # HTTP
    def _url(self, path: str) -> str:
        return self.cfg.get("openrouter.url").rstrip("/") + path

    def _headers(self) -> dict:
        key = self.cfg.secrets.get("OPENROUTER_API_KEY")
        if not key:
            raise ProviderError("auth", "OpenRouter API key is not configured")
        return {"Authorization": f"Bearer {key}"}

    @staticmethod
    def _raise(status: int, body: str) -> None:
        kind = {401: "auth", 402: "billing", 403: "billing", 429: "rate_limited", 408: "unavailable"}.get(status)
        raise ProviderError(kind or ("unavailable" if status >= 500 else "failed"), f"OpenRouter {status}: {body[:300]}")

    async def _json(self, method: str, path: str, **kwargs) -> dict:
        try:
            response = await self.http.request(method, self._url(path), headers=self._headers(), **kwargs)
        except httpx.HTTPError as exc:
            raise ProviderError("unavailable", f"OpenRouter unreachable: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            self._raise(response.status_code, response.text)
        return response.json()

    async def health(self) -> Health:
        if not self.cfg.get("openrouter.enabled"):
            return Health(False, "disabled (opt-in)", "disabled")
        try:
            await self._json("GET", "/key", timeout=15)
            spent = self.spent()
            return Health(True, f"key valid, ${spent['day']:.4f} spent today")
        except ProviderError as exc:
            return Health(False, str(exc), exc.kind)

    async def models(self) -> list[ModelInfo]:
        if not self.cfg.get("openrouter.enabled"):
            return []
        if time.time() - self._cache[0] < 3600:
            return self._cache[1]
        found: dict[str, ModelInfo] = {}
        for item in (await self._json("GET", "/models", timeout=30)).get("data", []):
            arch, params = item.get("architecture", {}), set(item.get("supported_parameters") or [])
            outputs, caps = arch.get("output_modalities") or ["text"], set()
            if "text" in outputs:
                caps |= {TEXT, STREAMING}
                caps |= {TOOLS} if "tools" in params else set()
                caps |= {STRUCTURED} if params & {"structured_outputs", "response_format"} else set()
                caps |= {VISION} if "image" in (arch.get("input_modalities") or []) else set()
            pricing = {k: float(item.get("pricing", {}).get(k) or 0) for k in ("prompt", "completion")}
            free = item["id"].endswith(":free")
            found[item["id"]] = ModelInfo("openrouter", item["id"], caps, item.get("name", ""), item.get("context_length"),
                                          paid=not free, pricing=pricing)
        for item in (await self._json("GET", "/images/models", timeout=30)).get("data", []):
            info = found.setdefault(item["id"], ModelInfo("openrouter", item["id"], set(), item.get("name", ""),
                                                          paid=not item["id"].endswith(":free")))
            info.capabilities.add(IMAGE_GEN)
        self._cache = (time.time(), list(found.values()))
        return self._cache[1]

    async def chat(self, model, messages, tools, schema, on_delta) -> ChatTurn:
        wire = []
        for m in messages:
            item: dict = {"role": m["role"], "content": m["content"]}
            if m.get("images"):
                item["content"] = [{"type": "text", "text": m["content"]}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}} for mime, b64 in m["images"]]
            if m.get("tool_calls"):
                item["tool_calls"] = [{"id": c["id"], "type": "function", "function": {
                    "name": c["name"], "arguments": json.dumps(c["args"])}} for c in m["tool_calls"]]
            if m["role"] == "tool":
                item["tool_call_id"] = m["tool_call_id"]
            wire.append(item)
        max_out = int(self.cfg.get("openrouter.max_output_tokens"))
        body = {"model": model.id, "messages": wire, "stream": True, "max_tokens": max_out, "usage": {"include": True}}
        if tools:
            body["tools"] = tools
        if schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
        # Characters / 3 overestimates prompt tokens, which is the safe direction for a cap.
        prompt_tokens = len(json.dumps(body)) / 3
        reserved = self._reserve(model, prompt_tokens * model.pricing.get("prompt", 0) + max_out * model.pricing.get("completion", 0))
        turn, calls, cost, started = ChatTurn(""), {}, None, False
        try:
            async with self.http.stream("POST", self._url("/chat/completions"), json=body, headers=self._headers()) as response:
                if response.status_code >= 400:
                    self._raise(response.status_code, (await response.aread()).decode(errors="replace"))
                started = True
                async for line in response.aiter_lines():
                    if not line.startswith("data: ") or line == "data: [DONE]":
                        continue
                    chunk = json.loads(line[6:])
                    if chunk.get("error"):
                        self._raise(int(chunk["error"].get("code") or 500), chunk["error"].get("message", ""))
                    if usage := chunk.get("usage"):
                        turn.input_tokens, turn.output_tokens = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
                        cost = usage.get("cost")
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            turn.text += delta["content"]
                            on_delta(delta["content"])
                        for part in delta.get("tool_calls") or []:
                            slot = calls.setdefault(part.get("index", 0), {"id": "", "name": "", "raw": ""})
                            slot["id"] = part.get("id") or slot["id"]
                            slot["name"] = (part.get("function") or {}).get("name") or slot["name"]
                            slot["raw"] += (part.get("function") or {}).get("arguments") or ""
        except BaseException as exc:
            if cost is None and started:
                cost = reserved  # cut off before usage arrived; assume the worst case was billed
            error = exc
            if isinstance(exc, httpx.HTTPError):
                error = ProviderError("network", f"OpenRouter connection failed: {type(exc).__name__}")
            error.spent = cost
            raise error from None
        finally:
            self._reserved = max(0.0, self._reserved - reserved)
            self._unrecorded += cost or 0.0
        for i, slot in sorted(calls.items()):
            try:
                args = json.loads(slot["raw"] or "{}")
            except ValueError:
                args = {"_invalid_json": slot["raw"]}
            turn.tool_calls.append({"id": slot["id"] or f"call_{i}", "name": slot["name"], "args": args})
        turn.cost_usd = cost
        return turn

    async def generate_image(self, model: str, prompt: str) -> AgentResult:
        info = await self._model(model)
        reserved = self._reserve(info, float(self.cfg.get("openrouter.image_estimate_usd")))
        cost = None
        try:
            body = await self._json("POST", "/images", json={"model": model, "prompt": prompt, "n": 1})
            cost = (body.get("usage") or {}).get("cost")
        except ProviderError as exc:
            if exc.kind in ("unavailable", "network"):  # connection lost: the image may have been billed
                cost = reserved
            exc.spent = cost
            raise
        finally:
            self._reserved = max(0.0, self._reserved - reserved)
            self._unrecorded += cost or 0.0
        images = [(d.get("media_type") or "image/png", base64.b64decode(d["b64_json"])) for d in body.get("data", []) if d.get("b64_json")]
        if not images:
            raise ProviderError("failed", f"{model} returned no image")
        return AgentResult(text=f"Generated {len(images)} image(s) with {model}", images=images, cost_usd=cost)

    async def close(self) -> None:
        await self.http.aclose()

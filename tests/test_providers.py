import base64
import json

import httpx
import pytest

from castellan.config import Config
from castellan.db import Database
from castellan.providers.base import AgentRequest, ProviderError
from castellan.providers.ollama import OllamaProvider
from castellan.providers.openrouter import OpenRouterProvider
from castellan.tools.registry import Tool, ToolResult


class Tools:
    def __init__(self):
        self.tools = [Tool("add", "Add", {"type": "object"}, None, "x")]
        self.seen = []

    async def call(self, name, args):
        self.seen.append((name, args))
        return ToolResult(str(args.get("a", 0) + args.get("b", 0)))


def ollama(home, chat):
    def handle(request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": "big:20b", "capabilities": ["completion", "tools"], "details": {"parameter_size": "20B", "context_length": 32768}},
                {"name": "see:4b", "capabilities": ["completion", "vision"], "details": {"parameter_size": "4B", "context_length": 8192}},
                {"name": "far-cloud", "capabilities": ["completion"], "remote_host": "https://ollama.com", "details": {"parameter_size": "600B", "context_length": 1}}]})
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "1"})
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[1, 0]]})
        return chat(json.loads(request.content))

    return OllamaProvider(Config(home), httpx.MockTransport(handle))


def ndjson(*chunks):
    return httpx.Response(200, text="\n".join(json.dumps(c) for c in chunks))


async def test_ollama_discovers_capabilities(home):
    models = {m.id: m for m in await ollama(home, None).models()}
    assert "tools" in models["big:20b"].capabilities and "vision" not in models["big:20b"].capabilities
    assert "vision" in models["see:4b"].capabilities
    assert models["far-cloud"].paid  # Ollama's cloud models are not local


async def test_ollama_tool_loop(home):
    def chat(body):
        if body["messages"][-1]["role"] == "tool":
            return ndjson({"message": {"content": f"sum is {body['messages'][-1]['content']}"}}, {"done": True, "prompt_eval_count": 4, "eval_count": 2})
        return ndjson({"message": {"tool_calls": [{"function": {"name": "add", "arguments": {"a": 2, "b": 3}}}]}}, {"done": True})

    tools = Tools()
    result = await ollama(home, chat).run_agent(AgentRequest("s", [{"role": "user", "content": "2+3"}], "big:20b", tools))
    assert result.text == "sum is 5" and tools.seen == [("add", {"a": 2, "b": 3})] and result.cost_usd is None


async def test_loop_stops_repeating_calls_and_respects_turn_limit(home):
    def chat(body):
        if not body.get("tools"):
            return ndjson({"message": {"content": "gave up"}}, {"done": True})
        return ndjson({"message": {"tool_calls": [{"function": {"name": "add", "arguments": {}}}]}}, {"done": True})

    tools = Tools()
    result = await ollama(home, chat).run_agent(AgentRequest("s", [{"role": "user", "content": "x"}], "big:20b", tools, max_turns=6))
    assert result.text == "gave up" and len(tools.seen) == 3


async def test_ollama_offline(home):
    def down(request):
        raise httpx.ConnectError("refused")

    provider = OllamaProvider(Config(home), httpx.MockTransport(down))
    health = await provider.health()
    assert not health.ok and health.kind == "unavailable"


# OpenRouter

MODELS = {"data": [
    {"id": "acme/pro", "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}, "supported_parameters": ["tools"],
     "context_length": 1000, "pricing": {"prompt": "0.000001", "completion": "0.00001"}},
    {"id": "acme/tiny:free", "architecture": {"output_modalities": ["text"]}, "context_length": 1000, "pricing": {"prompt": "0", "completion": "0"}},
    {"id": "anthropic/claude", "architecture": {"output_modalities": ["text"]}, "context_length": 1000, "pricing": {"prompt": "0.1", "completion": "0.1"}}]}


def router(home, monkeypatch, handle=None, **settings):
    monkeypatch.setenv("CASTELLAN_OPENROUTER_API_KEY", "sk-or-test-123456789")
    sent = []

    def base(request):
        sent.append(request)
        if request.url.path.endswith("/images/models"):
            return httpx.Response(200, json={"data": [{"id": "acme/paint", "name": "Paint"}]})
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json=MODELS)
        return handle(request)

    db = Database(":memory:")
    db.migrate()
    cfg = Config(home, {"openrouter": {"enabled": True, "allowed_models": ["acme/*", "anthropic/*"], **settings}})
    provider = OpenRouterProvider(cfg, db, httpx.MockTransport(base))
    provider.sent = sent
    return provider


def sse(*chunks):
    return httpx.Response(200, text=": comment\n\n" + "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n")


def req(model):
    return AgentRequest("s", [{"role": "user", "content": "hi"}], model)


async def test_openrouter_reports_actual_cost(home, monkeypatch):
    provider = router(home, monkeypatch, lambda r: sse({"choices": [{"delta": {"content": "he"}}]}, {"choices": [{"delta": {"content": "llo"}}]},
                                                       {"choices": [{"delta": {}}], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "cost": 0.0042}}))
    result = await provider.run_agent(req("acme/pro"))
    assert result.text == "hello" and result.cost_usd == 0.0042


@pytest.mark.parametrize("settings, model, words", [
    ({"enabled": False}, "acme/pro", "no model"),
    ({"allowed_models": []}, "acme/pro", "allowed_models"),
    ({}, "anthropic/claude", "blocked"),
    ({"daily_limit_usd": 0.0001}, "acme/pro", "daily_limit"),
    ({"monthly_limit_usd": 0.0001}, "acme/pro", "monthly_limit"),
])
async def test_openrouter_refuses_before_spending(home, monkeypatch, settings, model, words):
    def never(request):
        raise AssertionError("a paid request was sent")

    with pytest.raises(ProviderError, match=words):
        await router(home, monkeypatch, never, **settings).run_agent(req(model))


async def test_free_models_need_no_allowlist(home, monkeypatch):
    provider = router(home, monkeypatch, lambda r: sse({"choices": [{"delta": {"content": "ok"}}]}), allowed_models=[], daily_limit_usd=0)
    assert (await provider.run_agent(req("acme/tiny:free"))).text == "ok"


async def test_cost_of_unfinished_runs_counts_until_recorded(home, monkeypatch):
    class Cut(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n'
            raise httpx.ReadError("cut")

    provider = router(home, monkeypatch, lambda r: httpx.Response(200, stream=Cut()), daily_limit_usd=0.06)
    with pytest.raises(ProviderError) as err:
        await provider.run_agent(req("acme/pro"))
    assert err.value.spent > 0.04  # assumed billed in full
    with pytest.raises(ProviderError, match="daily_limit"):
        await provider.run_agent(req("acme/pro"))


async def test_openrouter_image_and_errors(home, monkeypatch):
    provider = router(home, monkeypatch, lambda r: httpx.Response(200, json={
        "data": [{"b64_json": base64.b64encode(b"img").decode(), "media_type": "image/webp"}], "usage": {"cost": 0.03}}))
    result = await provider.generate_image("acme/paint", "a castle")
    assert result.images == [("image/webp", b"img")] and result.cost_usd == 0.03
    provider = router(home, monkeypatch, lambda r: httpx.Response(402, json={"error": "no credit"}))
    with pytest.raises(ProviderError) as err:
        await provider.run_agent(req("acme/pro"))
    assert err.value.kind == "billing"

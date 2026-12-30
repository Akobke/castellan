"""Provider abstraction.

`run_agent` is the single entry point: run a model with tools until it answers.
Chat-style providers implement `chat` and inherit the tool loop. A provider that
brings its own loop (Claude Code) overrides `run_agent`.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

TEXT, TOOLS, VISION, IMAGE_GEN, EMBED, STRUCTURED, STREAMING = (
    "text", "tools", "vision", "image_generation", "embeddings", "structured", "streaming",
)


WAITING = ("rate_limited", "auth", "credentials", "billing")  # needs time or the owner, not another attempt
DOWN = (*WAITING, "unavailable", "network")


class ProviderError(Exception):
    """kind: one of
      rate_limited  the plan's or account's usage limit; reset_at is set only when the provider told us
      auth          the login expired or is missing        credentials  the key or token was rejected
      billing       refused so that nothing is billed      unavailable  the provider is down
      network       it could not be reached                capability   the model cannot do this
      context       the conversation is too long           failed       anything else
    """

    def __init__(self, kind: str, message: str, reset_at: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.reset_at = reset_at
        self.provider = ""  # filled in by the router


@dataclass
class ModelInfo:
    provider: str
    id: str
    capabilities: set[str]
    name: str = ""
    context_window: int | None = None
    paid: bool = False
    size: float = 0.0  # relative size, used only to rank local models
    pricing: dict[str, float] = field(default_factory=dict)  # USD per token: prompt, completion

    @property
    def ref(self) -> str:
        return f"{self.provider}/{self.id}"

    def public(self) -> dict:
        return {
            "ref": self.ref, "provider": self.provider, "id": self.id, "name": self.name or self.id,
            "capabilities": sorted(self.capabilities), "context_window": self.context_window,
            "paid": self.paid, "pricing": self.pricing,
        }


@dataclass
class Health:
    ok: bool
    detail: str = ""
    kind: str = ""
    reset_at: float | None = None


OnEvent = Callable[[str, Any], None]


@dataclass
class AgentRequest:
    system: str
    messages: list[dict]  # {role: user|assistant, content: str, images?: [(mime, b64)]}
    model: str = ""
    tools: Any = None  # ToolSession or None
    schema: dict | None = None
    session_id: str | None = None  # resume a provider session if supported
    prompt_if_resumed: str = ""  # sent instead of `messages` when resuming
    max_turns: int = 80
    effort: str = ""
    context_tokens: int = 0  # 0: the model's own window
    on_event: OnEvent = lambda kind, data: None


@dataclass
class AgentResult:
    text: str
    structured: Any = None
    session_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    images: list[tuple[str, bytes]] = field(default_factory=list)


@dataclass
class ChatTurn:
    text: str
    tool_calls: list[dict] = field(default_factory=list)  # {id, name, args}
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None


LABELS = {"claude": "Claude", "chatgpt": "ChatGPT", "anthropic": "Anthropic API", "openrouter": "OpenRouter", "ollama": "Ollama"}


class Provider:
    name = ""
    keeps_sessions = False  # can continue one of its earlier runs
    billing = "local"  # local | subscription | metered

    async def health(self) -> Health:
        raise NotImplementedError

    async def models(self) -> list[ModelInfo]:
        raise NotImplementedError

    async def run_agent(self, req: AgentRequest) -> AgentResult:
        raise NotImplementedError

    async def generate_image(self, model: str, prompt: str) -> AgentResult:
        raise ProviderError("capability", f"{self.name} cannot generate images")

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        raise ProviderError("capability", f"{self.name} cannot create embeddings")

    def plan_usage(self) -> list[dict]:
        """What a plan reported about its limits: {window, percent, resets_at, seen}. Never estimated."""
        return []

    async def close(self) -> None:
        return None


def parse_json(text: str) -> Any:
    """Parse JSON from a model reply, tolerating code fences and surrounding prose."""
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for i, char in enumerate(text):
        if char in "{[":
            try:
                return decoder.raw_decode(text[i:])[0]
            except ValueError:
                continue
    raise ValueError("no JSON found in model output")


def _estimate_tokens(messages: list[dict]) -> int:
    return sum(len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or "")) for m in messages) // 4


def _compact(messages: list[dict], limit_tokens: int) -> None:
    """Replace the oldest tool outputs with stubs until the conversation fits."""
    for message in messages:
        if _estimate_tokens(messages) <= limit_tokens:
            return
        if message["role"] == "tool" and len(message["content"]) > 200:
            message["content"] = message["content"][:120] + "\n[older tool output removed to save context]"


class ChatProvider(Provider):
    """Runs the tool loop on top of a plain chat-completion call."""

    async def chat(self, model: ModelInfo, messages: list[dict], tools: list[dict] | None,
                   schema: dict | None, on_delta: Callable[[str], None]) -> ChatTurn:
        raise NotImplementedError

    async def _model(self, model_id: str) -> ModelInfo:
        for info in await self.models():
            if info.id == model_id:
                return info
        raise ProviderError("capability", f"{self.name} has no model named {model_id}")

    async def run_agent(self, req: AgentRequest) -> AgentResult:
        total = AgentResult(text="", input_tokens=0, output_tokens=0)
        try:
            return await self._loop(req, total)
        except BaseException as exc:  # a failed run may still have cost money; report it to the router
            exc.spent = ((getattr(exc, "spent", None) or 0.0) + (total.cost_usd or 0.0)) or None
            raise

    async def _loop(self, req: AgentRequest, total: AgentResult) -> AgentResult:
        info = await self._model(req.model)
        messages: list[dict] = [{"role": "system", "content": req.system}] if req.system else []
        messages += [dict(m) for m in req.messages]
        specs = None
        if req.tools and TOOLS in info.capabilities:
            specs = [
                {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.schema}}
                for t in req.tools.tools
            ]
        budget = int(min(info.context_window or 8192, req.context_tokens or 10**9) * 0.7)
        recent: list[str] = []

        def account(turn: ChatTurn) -> None:
            total.input_tokens += turn.input_tokens
            total.output_tokens += turn.output_tokens
            if turn.cost_usd is not None:
                total.cost_usd = (total.cost_usd or 0.0) + turn.cost_usd

        for _ in range(req.max_turns):
            _compact(messages, budget)
            # Tools and a forced output format conflict, so the schema waits for the final call.
            schema = None if specs else req.schema
            turn = await self.chat(info, messages, specs, schema, lambda text: req.on_event("delta", text))
            account(turn)
            req.on_event("message_end", turn.text)
            total.text = turn.text
            if not turn.tool_calls:
                break
            messages.append({"role": "assistant", "content": turn.text, "tool_calls": turn.tool_calls})
            images: list[tuple[str, str]] = []
            for call in turn.tool_calls:
                signature = call["name"] + json.dumps(call["args"], sort_keys=True)
                recent.append(signature)
                if recent[-4:].count(signature) >= 4:
                    text, ok = "This exact call was already made 3 times in a row. Try something different.", False
                else:
                    result = await req.tools.call(call["name"], call["args"])
                    text, ok = result.text, result.ok
                    images += result.images
                messages.append({"role": "tool", "tool_call_id": call["id"], "name": call["name"],
                                 "content": text if ok else f"ERROR: {text}"})
            if images and VISION in info.capabilities:
                messages.append({"role": "user", "content": "Images returned by the tools:", "images": images})
        else:
            messages.append({"role": "user", "content": "Turn limit reached. Summarize what was done and what remains."})
            turn = await self.chat(info, messages, None, None, lambda text: req.on_event("delta", text))
            account(turn)
            total.text = turn.text

        if req.schema:
            try:
                total.structured = parse_json(total.text)
            except ValueError:
                messages += [{"role": "assistant", "content": total.text},
                             {"role": "user", "content": "Return that answer as JSON matching this schema only:\n"
                                                         + json.dumps(req.schema)}]
                turn = await self.chat(info, messages, None, req.schema, lambda text: None)
                account(turn)
                try:
                    total.structured = parse_json(turn.text)
                except ValueError as exc:
                    raise ProviderError("failed", f"{info.ref} did not return valid JSON") from exc
        return total

"""Model routing: classify the work, match capabilities, explain the choice, record the outcome."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field

from . import log
from .providers.base import (EMBED, IMAGE_GEN, STRUCTURED, TEXT, TOOLS, VISION, AgentRequest, AgentResult, Health,
                             ModelInfo, Provider, ProviderError)

logger = log.get("routing")

CATEGORIES = ("conversation", "reasoning", "coding", "infrastructure", "research", "image_generation",
              "image_analysis", "embeddings", "classification", "background")
ROLE_CATEGORY = {"coding": "coding", "devops": "infrastructure", "research": "research", "browser": "research",
                 "verifier": "reasoning"}
_RULES: list[tuple[str, str]] = [
    ("image_generation", r"\b(generate|create|draw|make|design|render)\b.{0,40}\b(image|picture|illustration|logo|icon|artwork|photo)\b"),
    ("coding", r"\b(code|coding|bug|refactor|unit tests?|pull request|repo(sitory)?|function|script|compile|stack ?trace|python|typescript|javascript|rust|golang)\b"),
    ("infrastructure", r"\b(docker|container|kubernetes|k8s|kubectl|terraform|ansible|nginx|systemd|systemctl|service|server|firewall|dns|network|disk|apt|package|deploy|ssh|cluster|vm)\b"),
    ("research", r"\b(research|look up|find out|sources?|compare|latest|news|documentation|article|web ?site)\b"),
    ("reasoning", r"\b(analy[sz]e|design|plan|architect(ure)?|evaluate|trade-?offs?|strategy|prove|explain why)\b"),
]


def classify(text: str, role: str = "", has_images: bool = False) -> tuple[str, str]:
    if role in ROLE_CATEGORY:
        return ROLE_CATEGORY[role], f"role '{role}'"
    if has_images:
        return "image_analysis", "message has image attachments"
    for category, pattern in _RULES:
        if match := re.search(pattern, text, re.I | re.S):
            return category, f"matched '{match.group(0)[:40]}'"
    return "conversation", "no specialized keywords"


@dataclass
class Choice:
    model: ModelInfo
    provider: Provider
    reason: str
    considered: list[dict] = field(default_factory=list)


class Router:
    """Chooses models and runs requests with recording and policy-controlled fallback."""

    def __init__(self, cfg, db, providers: dict[str, Provider], bus):
        self.cfg, self.db, self.providers, self.bus = cfg, db, providers, bus
        self._health: dict[str, tuple[float, Health]] = {}

    async def health(self, name: str, fresh: bool = False) -> Health:
        cached = self._health.get(name)
        if not fresh and cached and time.time() - cached[0] < 30:
            return cached[1]
        if name in ("claude", "ollama") and not self.cfg.get(f"{name}.enabled"):
            health = Health(False, "disabled in settings", "disabled")
        else:
            try:
                health = await self.providers[name].health()
            except Exception as exc:  # a broken provider must not break routing
                health = Health(False, f"{type(exc).__name__}: {exc}", "unavailable")
        self._health[name] = (time.time(), health)
        return health

    async def health_all(self, fresh: bool = False) -> dict[str, Health]:
        names = list(self.providers)
        return dict(zip(names, await asyncio.gather(*(self.health(n, fresh) for n in names))))

    async def models(self) -> list[ModelInfo]:
        async def one(name):
            if not (await self.health(name)).ok:
                return []
            try:
                return await self.providers[name].models()
            except ProviderError:
                return []
        return [m for group in await asyncio.gather(*(one(n) for n in self.providers)) for m in group]

    def _pick_auto(self, provider: str, category: str, models: list[ModelInfo]) -> list[ModelInfo]:
        """Order a provider's compatible models for `<provider>/auto`."""
        preferred = (self.cfg.get(f"{provider}.preferred") or {}).get(category)
        if provider == "ollama" and category == "embeddings":
            preferred = self.cfg.get("ollama.embedding_model") or preferred
        small_first = category in ("classification", "background")
        ordered = sorted(models, key=lambda m: (m.paid, m.size if small_first else -m.size,
                                                sum(m.pricing.values()), m.id))
        return sorted(ordered, key=lambda m: m.id != preferred)

    def _learned(self, category: str, refs: list[str]) -> list[str]:
        """Reorder by observed success rate, only among models with enough history."""
        minimum = self.cfg.get("routing.learned_min_samples")
        rates = {}
        for row in self.db.all("SELECT provider||'/'||model ref, COUNT(*) n, SUM(ok) good FROM routing_history "
                               "WHERE category=? AND created>? GROUP BY 1", (category, time.time() - 60 * 86400)):
            if row["n"] >= minimum:
                rates[row["ref"]] = ((row["good"] or 0) + 1) / (row["n"] + 2)
        if not all(r in rates for r in refs):
            return refs
        return sorted(refs, key=lambda r: -rates[r])

    async def choose(self, category: str, requires: set[str], prefer: str = "", exclude: set[str] = frozenset(),
                     wait_for_primary: bool = False) -> Choice:
        """Pick the first model that is allowed, healthy and capable. Raises with the reasons if none is.

        With `wait_for_primary`, a first choice that is only blocked for now (usage limit, login)
        raises instead of quietly handing the work to a weaker model."""
        considered: list[dict] = []
        first_problem: Health | None = None
        override = self.cfg.get("routing.override")
        candidates: list[tuple[str, str]] = []
        if prefer and prefer != "auto":
            candidates.append((prefer, "requested for this task"))
        if override and override != "auto":
            candidates.append((override, "manual selection"))
        policy = list(self.cfg.get(f"routing.policies.{category}") or [])
        if self.cfg.get("routing.learned"):
            policy = self._learned(category, policy)
        candidates += [(ref, f"policy for {category}") for ref in policy]

        for ref, why in candidates:
            provider_name, _, model_id = ref.partition("/")
            model_id = model_id or ("default" if provider_name == "claude" else "auto")
            provider = self.providers.get(provider_name)
            if not provider:
                considered.append({"model": ref, "rejected": "unknown provider"})
                continue
            health = await self.health(provider_name)
            if not health.ok:
                if wait_for_primary and not considered and health.kind in ("rate_limited", "auth", "billing"):
                    raise ProviderError(health.kind, health.detail, health.reset_at)
                considered.append({"model": ref, "rejected": health.detail})
                if first_problem is None and health.kind != "disabled":
                    first_problem = health
                continue
            try:
                models = await provider.models()
            except ProviderError as exc:
                considered.append({"model": ref, "rejected": str(exc)})
                continue
            if model_id == "auto":
                pool = self._pick_auto(provider_name, category, [m for m in models if requires <= m.capabilities])
                if not pool:
                    considered.append({"model": ref, "rejected": f"no model offers {', '.join(sorted(requires))}"})
            else:
                pool = [m for m in models if m.id == model_id]
                if not pool:
                    considered.append({"model": ref, "rejected": "model not available"})
                elif missing := requires - pool[0].capabilities:
                    considered.append({"model": ref, "rejected": f"lacks {', '.join(sorted(missing))}"})
                    pool = []
            for model in pool:
                if model.ref in exclude:
                    considered.append({"model": model.ref, "rejected": "already failed for this request"})
                    continue
                blocked = provider.model_allowed(model) if hasattr(provider, "model_allowed") else ""
                if not blocked and model.paid and provider.billing != "metered":
                    if why.startswith("policy"):
                        blocked = "remote metered model; select it explicitly to use it"
                if blocked:
                    considered.append({"model": model.ref, "rejected": blocked})
                    continue
                skipped = f"; skipped {', '.join(c['model'] + ' (' + c['rejected'][:80] + ')' for c in considered[:3])}" if considered else ""
                return Choice(model, provider, f"{category}: {why}{skipped}", considered)
        detail = "; ".join(f"{c['model']}: {c['rejected']}" for c in considered[:6]) or "no policy configured"
        kind = first_problem.kind if first_problem and first_problem.kind else "capability"
        raise ProviderError(kind, f"No usable model for {category} ({detail})", first_problem.reset_at if first_problem else None)

    def _record(self, choice: Choice, category: str, started: float, result: AgentResult | None, error: str,
                cost: float | None = None) -> None:
        cost = result.cost_usd if result else cost
        self.db.insert(
            "routing_history", task_id=log.task_var.get() or None, category=category, provider=choice.model.provider,
            model=choice.model.id, reason=choice.reason, considered=choice.considered,
            duration_ms=int((time.time() - started) * 1000), ok=int(result is not None), error=log.redact(error)[:500],
            input_tokens=result.input_tokens if result else None, output_tokens=result.output_tokens if result else None,
            cost_usd=cost, billing=choice.provider.billing, created=time.time())
        if hasattr(choice.provider, "settled"):
            choice.provider.settled(cost)
        log.event(logger, "model run finished", category=category, model=choice.model.ref, ok=result is not None,
                  ms=int((time.time() - started) * 1000), error=error[:200])

    async def _attempt(self, category: str, requires: set[str], prefer: str, call,
                       wait_for_primary: bool = False) -> tuple[AgentResult, Choice]:
        exclude: set[str] = set()
        first_error: ProviderError | None = None
        while True:
            try:
                choice = await self.choose(category, requires, prefer, exclude, wait_for_primary)
            except ProviderError as exc:
                raise first_error or exc from None
            log.event(logger, "model selected", category=category, model=choice.model.ref, reason=choice.reason)
            self.bus.publish("model.selected", task_id=log.task_var.get(), model=choice.model.ref, category=category, reason=choice.reason)
            started = time.time()
            try:
                result = await call(choice)
            except ProviderError as exc:
                self._record(choice, category, started, None, f"{exc.kind}: {exc}", getattr(exc, "spent", None))
                if exc.kind in ("auth", "rate_limited", "billing", "unavailable"):
                    self._health.pop(choice.model.provider, None)
                first_error = first_error or exc
                waits = wait_for_primary and exc.kind in ("rate_limited", "auth", "billing")
                if waits or not self.cfg.get("routing.fallback"):
                    raise
                exclude.add(choice.model.ref)
            except BaseException as exc:
                self._record(choice, category, started, None, type(exc).__name__, getattr(exc, "spent", None))
                raise
            else:
                self._record(choice, category, started, result, "")
                return result, choice

    async def run(self, category: str, req: AgentRequest, prefer: str = "", requires: set[str] | None = None,
                  wait_for_primary: bool = False) -> tuple[AgentResult, Choice]:
        needs = {TEXT} | (requires or set())
        if req.tools:
            needs.add(TOOLS)
        if req.schema and not req.tools:
            needs.add(STRUCTURED)
        if any(m.get("images") for m in req.messages):
            needs.add(VISION)
        session = req.session_id

        async def call(choice: Choice) -> AgentResult:
            req.model = choice.model.id
            req.session_id = session if choice.model.provider == "claude" else None
            return await choice.provider.run_agent(req)

        return await self._attempt(category, needs, prefer, call, wait_for_primary)

    async def image(self, prompt: str, prefer: str = "") -> tuple[AgentResult, Choice]:
        return await self._attempt("image_generation", {IMAGE_GEN}, prefer,
                                   lambda c: c.provider.generate_image(c.model.id, prompt))

    async def embed(self, texts: list[str], model_ref: str = "") -> tuple[list[list[float]], str]:
        """Embeddings are frequent and local, so they are not written to routing history."""
        choice = await self.choose("embeddings", {EMBED}, model_ref)
        return await choice.provider.embed(choice.model.id, texts), choice.model.ref

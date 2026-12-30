"""Claude with Anthropic API billing. Off until the owner enables it, and used only when the owner selects it.

It runs the same Claude Code CLI as the subscription provider, but with the owner's API key and an empty CLI
profile, so the subscription login cannot be mixed in. Three things must hold for every run: the recorded
authorization, a stored key, and room in the daily, monthly and per-run limits.
"""
from __future__ import annotations

import datetime as dt
import time

from .base import Health, ProviderError
from .claude import ClaudeProvider

SETTING = "anthropic_api.authorization"


class AnthropicApiProvider(ClaudeProvider):
    name = "anthropic"
    billing = "metered"
    keeps_sessions = False
    login_args = ()  # it has a key, not a sign-in

    def __init__(self, cfg, db):
        super().__init__(cfg)
        self.db = db

    # Authorization
    def authorization(self) -> dict | None:
        return self.db.setting(SETTING) if self.db else None

    def authorize(self, actor: str) -> None:
        """Called only after the owner confirmed the approval request (see approvals.py)."""
        if not self.cfg.secrets.get("ANTHROPIC_API_KEY"):
            raise ValueError("store an API key first: castellan set-secret ANTHROPIC_API_KEY")
        self.db.set_setting(SETTING, {"by": actor, "at": time.time()})
        self.db.audit(actor, "api_billing.enable", f"limits ${self.cfg.get('anthropic.daily_limit_usd')}/day ${self.cfg.get('anthropic.monthly_limit_usd')}/month")

    def revoke(self, actor: str) -> None:
        self.db.set_setting(SETTING, None)
        self.db.audit(actor, "api_billing.disable")

    def plan_usage(self) -> list[dict]:
        return []

    # Budget
    def spent(self) -> dict[str, float]:
        day = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        query = "SELECT COALESCE(SUM(cost_usd),0) FROM routing_history WHERE provider='anthropic' AND created>=?"
        return {"day": self.db.scalar(query, (day.timestamp(),)), "month": self.db.scalar(query, (day.replace(day=1).timestamp(),))}

    def _room(self) -> float:
        spent = self.spent()
        return min(self.cfg.get("anthropic.daily_limit_usd") - spent["day"], self.cfg.get("anthropic.monthly_limit_usd") - spent["month"],
                   self.cfg.get("anthropic.run_limit_usd"))

    # Differences from the subscription provider
    def env(self) -> dict[str, str]:
        env = super().env()
        env.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
        profile = self.cfg.dir("run") / "api-profile"
        profile.mkdir(exist_ok=True)
        env.update({"CLAUDE_CONFIG_DIR": str(profile), "ANTHROPIC_API_KEY": self.cfg.secrets.get("ANTHROPIC_API_KEY")})
        return env

    async def health(self, fresh: bool = False) -> Health:
        if not self.authorization():
            return Health(False, "API billing is off (the owner can enable it with /provider-enable-api)", "disabled")
        if not self.cfg.secrets.get("ANTHROPIC_API_KEY"):
            return Health(False, "API billing is enabled, but no key is stored", "disabled")
        if not self.binary():
            return Health(False, "Claude Code CLI not found", "unavailable")
        if self._blocked and time.time() < self._blocked[1]:
            return self._blocked[0]
        if self._room() <= 0:
            return Health(False, "the API spending limit is reached", "billing")
        return Health(True, f"API billing on, ${self.spent()['day']:.2f} spent today")

    async def models(self):
        found = await super().models()
        for model in found:
            model.provider, model.paid = self.name, True
        return [m for m in found if m.id in self.cfg.get("anthropic.models")]

    def _command(self, req, run_dir):
        return [*super()._command(req, run_dir), "--max-budget-usd", f"{max(self._room(), 0.01):.2f}"]

    def _check_source(self, source: str) -> None:
        if source != "ANTHROPIC_API_KEY":
            raise ProviderError("failed", f"expected the stored API key, but Claude Code uses '{source}'")

    def _cost(self, msg: dict) -> float | None:
        return msg.get("total_cost_usd")

    def _check_limits(self, info: dict) -> None:
        self.limits = {**info, "seen": time.time()}

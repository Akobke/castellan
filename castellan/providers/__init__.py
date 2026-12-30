from .base import Provider
from .anthropic_api import AnthropicApiProvider
from .chatgpt import ChatGPTProvider
from .claude import ClaudeProvider
from .local_embed import LocalEmbedProvider
from .ollama import OllamaProvider
from .openrouter import OpenRouterProvider


def build(cfg, db) -> dict[str, Provider]:
    """To add a provider: subclass Provider (or ChatProvider) and register it here."""
    providers = {
        "claude": ClaudeProvider(cfg),
        "chatgpt": ChatGPTProvider(cfg),
        "anthropic": AnthropicApiProvider(cfg, db),
        "ollama": OllamaProvider(cfg),
        "openrouter": OpenRouterProvider(cfg, db),
        "local": LocalEmbedProvider(cfg),
    }
    return providers

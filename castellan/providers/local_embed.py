"""CPU embeddings through fastembed, for hosts without an Ollama embedding model."""
from __future__ import annotations

import asyncio
import importlib.util

from .base import EMBED, Health, ModelInfo, Provider

MODEL = "BAAI/bge-small-en-v1.5"


class LocalEmbedProvider(Provider):
    name = "local"
    billing = "local"

    def __init__(self, cfg):
        self.cfg = cfg
        self._model = None
        self._lock = asyncio.Lock()

    async def health(self) -> Health:
        if importlib.util.find_spec("fastembed") is None:
            return Health(False, "fastembed is not installed; memory search uses keywords only", "capability")
        return Health(True, MODEL)

    async def models(self) -> list[ModelInfo]:
        return [ModelInfo("local", MODEL, {EMBED}, "BGE small (CPU)", 512)] if importlib.util.find_spec("fastembed") else []

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        def work():
            if self._model is None:
                from fastembed import TextEmbedding

                self._model = TextEmbedding(MODEL, cache_dir=str(self.cfg.dir("models")))
            return [v.tolist() for v in self._model.embed(texts)]

        async with self._lock:
            return await asyncio.to_thread(work)

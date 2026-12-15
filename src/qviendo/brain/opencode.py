"""OpenCode local v2 brain adapter placeholder (verified API details: docs/opencode-p0.md)."""
from __future__ import annotations

from .base import BrainRequest

PRIMARY_MODEL = "opencode-go/deepseek-v4.1-flash"
FALLBACK_MODELS = (
    "opencode-go/muse-ember-1.1-free",
    "opencode-go/subq-savant-1.4-free",
)


class OpenCodeBrain:
    def __init__(self, model: str = PRIMARY_MODEL) -> None:
        self.model = model

    async def complete(self, request: BrainRequest) -> dict:  # pragma: no cover - v1
        raise NotImplementedError("Implementación completa del adapter llega en v1; ver P0.")

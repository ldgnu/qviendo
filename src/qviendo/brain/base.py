"""Brain adapter interface (v0 skeleton)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class BrainRequest:
    messages: list[dict] = field(default_factory=list)
    frames_jpeg: list[bytes] = field(default_factory=list)


class BrainAdapter(Protocol):
    async def complete(self, request: BrainRequest) -> dict: ...

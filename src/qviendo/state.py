"""Session state primitives (v0 skeleton)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from time import time


class SessionState(str, Enum):
    IDLE = "IDLE"
    STARTING = "STARTING"
    OBSERVING = "OBSERVING"
    THINKING = "THINKING"
    WAITING_CONFIRM = "WAITING_CONFIRM"
    EXECUTING = "EXECUTING"
    PAUSED_HUMAN = "PAUSED_HUMAN"
    ABORTED = "ABORTED"
    DONE = "DONE"


@dataclass
class RuntimeStatus:
    state: str = SessionState.IDLE.value
    mode: str = "text"  # canonical: "text" | "voice" (stub v0)
    overlay: str = "unknown"
    pid: int | None = None
    updated_at: float = field(default_factory=time)

    def to_dict(self) -> dict:
        return asdict(self)

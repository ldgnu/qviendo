"""Session state primitives."""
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
    PAUSED = "PAUSED"
    ABORTED = "ABORTED"
    DONE = "DONE"


@dataclass
class RuntimeStatus:
    state: str = SessionState.IDLE.value
    mode: str = "text"  # canonical: "text" | "voice"
    run_mode: str = "drive"  # drive | dry-run | guide
    capture_mode: str = "output"  # output | window
    overlay: str = "unknown"
    pid: int | None = None
    updated_at: float = field(default_factory=time)
    session_id: str | None = None
    active_model: str | None = None
    last_error: str | None = None
    reason: str | None = None
    actions: int = 0
    model_calls: int = 0
    human_input: str = "unknown"
    listening: bool = False
    transcribing: bool = False
    transcript: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

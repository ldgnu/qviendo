"""STT adapter interfaces and errors (v2)."""
from __future__ import annotations

from typing import Any, Protocol


class STTError(RuntimeError):
    """Base STT failure (never include API keys or raw audio in messages)."""


class STTNotConfigured(STTError):
    """Adapter/key not configured; carries a safe reason."""


class STTCancelled(STTError):
    """Transcription cancelled by the caller."""


class STTAdapter(Protocol):
    name: str

    def transcribe(
        self,
        wav_bytes: bytes,
        language: str = "es",
        cancel_event: Any = None,
    ) -> str: ...


def adapter_status(name: str, status: str, reason: str | None = None, **extra) -> dict:
    out = {"engine": name, "status": status, "reason": reason}
    out.update(extra)
    return out


__all__ = [
    "STTAdapter",
    "STTCancelled",
    "STTError",
    "STTNotConfigured",
    "adapter_status",
]

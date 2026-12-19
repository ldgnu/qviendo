"""STT adapter placeholder (opencode-voice) — v2 optional/dormant."""
from __future__ import annotations

from .base import STTNotConfigured, adapter_status

NAME = "opencode-voice"
STATUS = "not_configured"
REASON = "pendiente integrar opencode voice v2"


class OpenCodeVoiceSTT:
    name = NAME

    def __init__(self, *args, **kwargs) -> None:
        pass

    def transcribe(self, wav_bytes: bytes, language: str = "es", cancel_event=None) -> str:
        raise STTNotConfigured(f"{NAME}: {REASON}")

    def status(self) -> dict:
        return adapter_status(NAME, STATUS, REASON)


def status() -> dict:
    return OpenCodeVoiceSTT().status()


def get_adapter(*args, **kwargs) -> OpenCodeVoiceSTT:
    return OpenCodeVoiceSTT(*args, **kwargs)


__all__ = ["NAME", "REASON", "STATUS", "OpenCodeVoiceSTT", "get_adapter", "status"]

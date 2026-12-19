"""STT adapter placeholder (opencode-audio) — v2 optional/dormant."""
from __future__ import annotations

from .base import STTNotConfigured, adapter_status

NAME = "opencode-audio"
STATUS = "not_configured"
REASON = "pendiente integrar audio nativo vía API local opencode v2"


class OpenCodeAudioSTT:
    name = NAME

    def __init__(self, *args, **kwargs) -> None:
        pass

    def transcribe(self, wav_bytes: bytes, language: str = "es", cancel_event=None) -> str:
        raise STTNotConfigured(f"{NAME}: {REASON}")

    def status(self) -> dict:
        return adapter_status(NAME, STATUS, REASON)


def status() -> dict:
    return OpenCodeAudioSTT().status()


def get_adapter(*args, **kwargs) -> OpenCodeAudioSTT:
    return OpenCodeAudioSTT(*args, **kwargs)


__all__ = ["NAME", "REASON", "STATUS", "OpenCodeAudioSTT", "get_adapter", "status"]

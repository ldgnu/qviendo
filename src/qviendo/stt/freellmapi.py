"""STT adapter placeholder (freellmapi) — v2 optional/dormant."""
from __future__ import annotations

from .base import STTNotConfigured, adapter_status

NAME = "freellmapi"
STATUS = "disabled"
REASON = "opcional dormido: audio Gemini dio 502; sólo si se habilita FREELLMAPI_API_KEY"


class FreellmapiSTT:
    name = NAME

    def __init__(self, *args, **kwargs) -> None:
        pass

    def transcribe(self, wav_bytes: bytes, language: str = "es", cancel_event=None) -> str:
        raise STTNotConfigured(f"{NAME}: {REASON}")

    def status(self) -> dict:
        return adapter_status(NAME, STATUS, REASON)


def status() -> dict:
    return FreellmapiSTT().status()


def get_adapter(*args, **kwargs) -> FreellmapiSTT:
    return FreellmapiSTT(*args, **kwargs)


__all__ = ["NAME", "REASON", "STATUS", "FreellmapiSTT", "get_adapter", "status"]

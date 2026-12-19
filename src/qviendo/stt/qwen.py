"""STT adapter placeholder (qwen) — v2 optional/dormant."""
from __future__ import annotations

from .base import STTNotConfigured, adapter_status

NAME = "qwen"
STATUS = "not_configured"
REASON = "modelo local Qwen3-ASR-1.7B no instalado (sólo tiny 75MB descartado)"


class QwenSTT:
    name = NAME

    def __init__(self, *args, **kwargs) -> None:
        pass

    def transcribe(self, wav_bytes: bytes, language: str = "es", cancel_event=None) -> str:
        raise STTNotConfigured(f"{NAME}: {REASON}")

    def status(self) -> dict:
        return adapter_status(NAME, STATUS, REASON)


def status() -> dict:
    return QwenSTT().status()


def get_adapter(*args, **kwargs) -> QwenSTT:
    return QwenSTT(*args, **kwargs)


__all__ = ["NAME", "REASON", "STATUS", "QwenSTT", "get_adapter", "status"]

"""STT adapters registry (v2). Default/winner engine: Groq whisper-large-v3."""
from __future__ import annotations

import os

from .base import STTAdapter, STTCancelled, STTError, STTNotConfigured, adapter_status
from .groq import GroqSTT, groq_status
from . import freellmapi, opencode_audio, opencode_voice, qwen

DEFAULT_ENGINE = "groq"
_ALIASES = {
    "groq": "groq",
    "whisper": "groq",
    "freellmapi": "freellmapi",
    "qwen": "qwen",
    "opencode-audio": "opencode-audio",
    "opencode_audio": "opencode-audio",
    "opencode-voice": "opencode-voice",
    "opencode_voice": "opencode-voice",
}


def engine_status(name: str | None = None) -> dict:
    key = _ALIASES.get(str(name or DEFAULT_ENGINE).strip().lower(), "groq")
    if key == "groq":
        return groq_status()
    if key == "freellmapi":
        return freellmapi.status()
    if key == "qwen":
        return qwen.status()
    if key == "opencode-audio":
        return opencode_audio.status()
    return opencode_voice.status()


def registry_status() -> dict:
    return {
        "default": DEFAULT_ENGINE,
        "engines": {
            name: engine_status(name)
            for name in ("groq", "freellmapi", "qwen", "opencode-audio", "opencode-voice")
        },
    }


def get_stt(name: str | None = None, **kwargs):
    raw = name or os.environ.get("QVIENDO_STT") or DEFAULT_ENGINE
    key = _ALIASES.get(str(raw).strip().lower())
    if not key:
        raise STTNotConfigured(f"engine STT desconocido: {raw!r}")
    if key == "groq":
        return GroqSTT(**kwargs)
    if key == "freellmapi":
        return freellmapi.get_adapter(**kwargs)
    if key == "qwen":
        return qwen.get_adapter(**kwargs)
    if key == "opencode-audio":
        return opencode_audio.get_adapter(**kwargs)
    return opencode_voice.get_adapter(**kwargs)


__all__ = [
    "DEFAULT_ENGINE",
    "GroqSTT",
    "STTAdapter",
    "STTCancelled",
    "STTError",
    "STTNotConfigured",
    "engine_status",
    "get_stt",
    "registry_status",
]

"""Groq Whisper STT adapter (``whisper-large-v3``) — v2 winner.

Key source: ``GROQ_API_KEY`` env or ``~/.config/groq/api_key`` (read-only,
trimmed, never printed/logged). Multipart upload is built in memory from WAV
bytes; retries once on 429/5xx with a short cancelable backoff; never retries
401/403.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from .base import STTCancelled, STTError, STTNotConfigured, adapter_status

GROQ_TRANSCRIPTIONS_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_MODEL = "whisper-large-v3"
MAX_AUDIO_BYTES = 25 * 1024 * 1024  # Groq endpoint limit (25 MB)


def default_key_path() -> Path:
    override = os.environ.get("QVIENDO_GROQ_KEY_FILE")
    if override:
        return Path(override)
    return Path.home() / ".config" / "groq" / "api_key"


def load_groq_api_key(env: dict[str, str] | None = None, key_path: str | Path | None = None) -> str:
    """Read key from env or file; never returns/logs anything on failure."""
    src = os.environ if env is None else env
    from_env = str(src.get("GROQ_API_KEY", "") or "").strip()
    if from_env:
        return from_env
    path = Path(key_path) if key_path else default_key_path()
    try:
        if not path.is_file():
            raise STTNotConfigured(
                "Groq API key no configurada: exportar GROQ_API_KEY o crear "
                "~/.config/groq/api_key (0600)"
            )
        value = path.read_text(encoding="utf-8", errors="replace").strip()
    except STTNotConfigured:
        raise
    except OSError:
        raise STTNotConfigured("no se pudo leer ~/.config/groq/api_key") from None
    if not value:
        raise STTNotConfigured("archivo de API key de Groq vacío")
    return value


class GroqSTT:
    name = "groq"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        key_path: str | Path | None = None,
        model: str = GROQ_MODEL,
        endpoint: str = GROQ_TRANSCRIPTIONS_URL,
        timeout: float = 60.0,
        connect_timeout: float = 10.0,
        retry_backoff: float = 0.5,
        max_audio_bytes: int = MAX_AUDIO_BYTES,
        sleep: Callable[[float], None] | None = None,
        http_post: Callable | None = None,
    ) -> None:
        self._api_key = api_key
        self.key_path = Path(key_path) if key_path else None
        self.model = model
        self.endpoint = endpoint
        self.timeout = float(timeout)
        self.connect_timeout = float(connect_timeout)
        self.retry_backoff = float(retry_backoff)
        self.max_audio_bytes = int(max_audio_bytes)
        self._sleep = sleep or time.sleep
        self._http_post = http_post
        self.last_latency_ms: float | None = None

    def _key(self) -> str:
        if self._api_key is not None:
            val = str(self._api_key).strip()
            if not val:
                raise STTNotConfigured("Groq API key vacía")
            return val
        return load_groq_api_key(key_path=self.key_path)

    def _backoff(self, cancel_event: Any) -> None:
        remaining = max(0.0, self.retry_backoff)
        while remaining > 0:
            if cancel_event is not None and cancel_event.is_set():
                raise STTCancelled("transcripción cancelada")
            step = min(0.05, remaining)
            self._sleep(step)
            remaining -= step
        if cancel_event is not None and cancel_event.is_set():
            raise STTCancelled("transcripción cancelada")

    def _post(self, key: str, wav_bytes: bytes, language: str):
        post = self._http_post
        if post is None:
            import requests

            post = requests.post
        data = {
            "model": self.model,
            "language": language,
            "response_format": "json",
            "temperature": "0",
        }
        files = {"file": ("audio.wav", wav_bytes, "audio/wav")}
        headers = {"Authorization": f"Bearer {key}"}
        return post(
            self.endpoint,
            headers=headers,
            data=data,
            files=files,
            timeout=(self.connect_timeout, self.timeout),
        )

    def transcribe(
        self,
        wav_bytes: bytes,
        language: str = "es",
        cancel_event: Any = None,
    ) -> str:
        if not isinstance(wav_bytes, (bytes, bytearray)) or not wav_bytes:
            raise STTError("audio vacío para transcribir")
        if len(wav_bytes) > self.max_audio_bytes:
            raise STTError(
                f"audio demasiado grande para STT ({len(wav_bytes)} bytes; "
                f"máx {self.max_audio_bytes})"
            )
        key = self._key()
        lang = str(language or "es").strip() or "es"
        t0 = time.monotonic()
        last_error: str | None = None
        for attempt in range(2):
            if cancel_event is not None and cancel_event.is_set():
                raise STTCancelled("transcripción cancelada")
            try:
                resp = self._post(key, bytes(wav_bytes), lang)
            except Exception as exc:  # noqa: BLE001
                name = type(exc).__name__
                low = name.lower()
                detail = str(exc).lower()
                if "timeout" in low or "timeout" in detail or "timed out" in detail:
                    raise STTError("Groq timeout al transcribir") from None
                raise STTError(f"Groq error de red ({name})") from None
            status = int(getattr(resp, "status_code", 0) or 0)
            if 200 <= status < 300:
                try:
                    payload = resp.json()
                except Exception:
                    raise STTError("Groq: respuesta JSON inválida") from None
                text = payload.get("text") if isinstance(payload, dict) else None
                if not isinstance(text, str):
                    raise STTError("Groq: respuesta sin campo text")
                self.last_latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
                return text.strip()
            if status in (401, 403):
                raise STTError(f"Groq: credencial inválida o sin permiso (HTTP {status})")
            if status == 429 and attempt == 0:
                last_error = "HTTP 429"
                self._backoff(cancel_event)
                continue
            if 500 <= status <= 599 and attempt == 0:
                last_error = f"HTTP {status}"
                self._backoff(cancel_event)
                continue
            if status == 429:
                raise STTError("Groq rate limit (HTTP 429)")
            if 500 <= status <= 599:
                raise STTError(f"Groq error del servidor (HTTP {status})")
            raise STTError(f"Groq rechazó la solicitud (HTTP {status})")
        raise STTError(f"Groq falló tras reintento ({last_error or 'error'})")

    def status(self) -> dict:
        try:
            self._key()
            configured = True
            reason = None
        except STTError as exc:
            configured = False
            reason = str(exc)
        return adapter_status(
            "groq",
            "configured" if configured else "not_configured",
            reason,
            model=self.model,
            endpoint=self.endpoint,
        )


def groq_status() -> dict:
    return GroqSTT().status()


__all__ = [
    "GROQ_MODEL",
    "GROQ_TRANSCRIPTIONS_URL",
    "GroqSTT",
    "MAX_AUDIO_BYTES",
    "default_key_path",
    "groq_status",
    "load_groq_api_key",
]

"""Optional freellmapi fallback adapter (only if FREELLMAPI_API_KEY is in env).

Disabled by default. The key is only read from the process environment, never
from files, never logged/printed.
"""
from __future__ import annotations

import base64
import os
import threading

from .base import BrainCancelled
from ..http_util import JsonHttpClient, RequestCancelled

PRIMARY_MODEL = "gemini-3.6-flash"
DEFAULT_BASE_URL = "https://llm.solisjavier.com.ar"
ENABLED_ENV = "QVIENDO_ENABLE_FREELLMAPI"


def is_enabled(env: dict[str, str] | None = None, explicit: bool | None = None) -> bool:
    src = os.environ if env is None else env
    if not src.get("FREELLMAPI_API_KEY"):
        return False
    if explicit is not None:
        return bool(explicit)
    flag = str(src.get(ENABLED_ENV, "")).strip().lower()
    return flag in ("1", "true", "yes", "on")


class FreellmapiCallError(RuntimeError):
    pass


def build_chat_payload(prompt_text: str, frames_jpeg: list[bytes], model: str = PRIMARY_MODEL) -> dict:
    content: list[dict] = [{"type": "text", "text": prompt_text}]
    for jpg in frames_jpeg[-1:]:
        b64 = base64.b64encode(jpg).decode("ascii")
        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}})
    return {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0,
    }


def call_freellmapi(
    prompt_text: str,
    frames_jpeg: list[bytes],
    *,
    api_key: str,
    model: str = PRIMARY_MODEL,
    timeout: float = 60.0,
    cancel_event: threading.Event | None = None,
    base_url: str = DEFAULT_BASE_URL,
    client: JsonHttpClient | None = None,
) -> str:
    """Call the OpenAI-compatible freellmapi endpoint and return assistant text."""
    if cancel_event is not None and cancel_event.is_set():
        raise BrainCancelled("cancelled")
    client = client or JsonHttpClient(base_url, timeout=timeout)
    payload = build_chat_payload(prompt_text, frames_jpeg, model=model)
    try:
        status, data = client.request(
            "POST",
            "/v1/chat/completions",
            payload,
            timeout=timeout,
            cancel_event=cancel_event,
            headers_extra={"Authorization": "Bearer " + api_key},
        )
    except RequestCancelled as exc:
        raise BrainCancelled("cancelled") from exc
    except Exception as exc:  # noqa: BLE001
        raise FreellmapiCallError(f"freellmapi transport error: {type(exc).__name__}") from exc
    if status < 200 or status >= 300:
        raise FreellmapiCallError(f"freellmapi HTTP {status}")
    try:
        choices = data.get("choices") if isinstance(data, dict) else None
        msg = choices[0]["message"] if isinstance(choices, list) and choices else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if isinstance(content, list):
            text = "\n".join(
                str(c.get("text", "")) for c in content if isinstance(c, dict) and c.get("type") == "text"
            )
        else:
            text = str(content or "")
    except Exception as exc:  # noqa: BLE001
        raise FreellmapiCallError("freellmapi malformed response") from exc
    if not text.strip():
        raise FreellmapiCallError("freellmapi empty response")
    return text


__all__ = [
    "DEFAULT_BASE_URL",
    "ENABLED_ENV",
    "PRIMARY_MODEL",
    "FreellmapiCallError",
    "build_chat_payload",
    "call_freellmapi",
    "is_enabled",
]

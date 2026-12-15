"""Hotkey command helpers (v0: forward to daemon over control socket)."""
from __future__ import annotations

from .control import request_daemon

VALID_HOTKEYS = ("toggle", "mode")


def send_hotkey(action: str) -> dict:
    if action not in VALID_HOTKEYS:
        raise ValueError(f"hotkey must be one of {VALID_HOTKEYS}")
    return request_daemon("hotkey", arg=action)

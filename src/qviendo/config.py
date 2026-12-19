"""Runtime paths and defaults for qviendo.

Rules: no secrets are read or stored here. All paths live under XDG runtime/state
directories, except model frames that are kept in memory only.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "qviendo"
PRIMARY_PROVIDER = "opencode-go"
PRIMARY_MODEL = "deepseek-v4.1-flash"
PRIMARY_MODEL_REF = f"{PRIMARY_PROVIDER}/{PRIMARY_MODEL}"
# muse-ember-1.1-free fails with tool_choice on the tool-less qviendo profile
# (docs/opencode-p0.md); fallback chain uses only subq-savant-1.4-free.
FALLBACK_FREE_MODELS = ("subq-savant-1.4-free",)
FREELMAPI_FALLBACK_MODEL = "gemini-3.6-flash"


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(base) / APP_NAME


def state_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / APP_NAME


def control_socket_path() -> Path:
    override = os.environ.get("QVIENDO_CONTROL_SOCK")
    return Path(override) if override else runtime_dir() / "control.sock"


def overlay_socket_path() -> Path:
    override = os.environ.get("QVIENDO_OVERLAY_SOCK")
    return Path(override) if override else runtime_dir() / "overlay.sock"


CAPTURE_MODES = ("output", "window")
SESSION_MODES = ("drive", "dry-run", "guide")


def default_capture_mode() -> str:
    value = str(os.environ.get("QVIENDO_CAPTURE_MODE", "output")).strip().lower()
    return value if value in CAPTURE_MODES else "output"


def ensure_runtime_dir() -> Path:
    d = runtime_dir()
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    return d


@dataclass
class FrameLimits:
    max_width: int = 1280
    max_height: int = 720
    jpeg_quality: int = 70
    tile_cols: int = 16
    tile_rows: int = 9
    tile_diff_threshold: int = 12
    tile_changed_ratio: float = 0.004


@dataclass
class OverlayConfig:
    hide_timeout_s: float = 1.5
    show_timeout_s: float = 1.0
    socket_path: Path = field(default_factory=overlay_socket_path)

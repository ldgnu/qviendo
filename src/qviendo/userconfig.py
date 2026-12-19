"""Small user-config helpers: per-app notes and consent record.

Never logs or prints note contents or secrets. Files are optional and read with
bounded size; invalid JSON/types are ignored. Paths:
  * ``$XDG_CONFIG_HOME/qviendo/apps.json`` (default ``~/.config/qviendo``)
  * ``$XDG_CONFIG_HOME/qviendo/consent.json``
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

APP_NAME = "qviendo"
MAX_APPS_JSON_BYTES = 64 * 1024
MAX_NOTE_LEN = 500


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_NAME


def apps_notes_path() -> Path:
    return config_dir() / "apps.json"


def consent_path() -> Path:
    return config_dir() / "consent.json"


def _read_small_json(path: Path, max_bytes: int) -> dict:
    try:
        st = path.stat()
        if st.st_size > max_bytes:
            return {}
        raw = path.read_text(encoding="utf-8", errors="replace")
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def load_app_notes() -> dict[str, str]:
    """Return validated ``{app_id: note}``; invalid entries are ignored."""
    raw = _read_small_json(apps_notes_path(), MAX_APPS_JSON_BYTES)
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        app_id = key.strip()
        note = value.strip()
        if not app_id or not note:
            continue
        out[app_id] = note[:MAX_NOTE_LEN]
    return out


def note_for_app(app_id: str | None) -> str | None:
    """Exact app_id match first; wildcard suffix ``prefix*`` documented too."""
    if not isinstance(app_id, str) or not app_id.strip():
        return None
    app = app_id.strip()
    notes = load_app_notes()
    if app in notes:
        return notes[app]
    # Prefix/wildcard keys: e.g. "firefox*" matches "firefox-esr" / "firefox".
    best: tuple[int, str] | None = None
    for key, note in notes.items():
        if key.endswith("*"):
            prefix = key[:-1]
            if prefix and app.startswith(prefix):
                if best is None or len(prefix) > best[0]:
                    best = (len(prefix), note)
    return best[1] if best else None


def read_consent() -> dict:
    data = _read_small_json(consent_path(), 8 * 1024)
    return data if isinstance(data, dict) else {}


def consent_accepted() -> bool:
    return read_consent().get("accepted") is True


def write_consent(model: str, provider: str, *, explicit_flag: bool = False) -> dict:
    directory = config_dir()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        directory.chmod(0o700)
    except OSError:
        pass
    payload = {
        "accepted": True,
        "accepted_at": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "provider": provider,
        "frames_leave_device": True,
        "private_capture_option": "--private / capture_mode=window",
        "explicit_flag": bool(explicit_flag),
    }
    path = consent_path()
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return {"path": str(path), **payload}


__all__ = [
    "apps_notes_path",
    "config_dir",
    "consent_accepted",
    "consent_path",
    "load_app_notes",
    "note_for_app",
    "read_consent",
    "write_consent",
]

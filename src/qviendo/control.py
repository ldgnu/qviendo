"""Unix-socket control channel used by CLI subcommands and the daemon (v1a).

Wire format: one JSON object per line over AF_UNIX SOCK_STREAM.
Commands: do/status/stop/confirm/resume/hotkey.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path

from .config import control_socket_path


class ControlUnavailable(RuntimeError):
    """Raised when the daemon does not answer on its control socket."""


def request_daemon(cmd: str, timeout: float = 1.0, sock_path: Path | None = None, **fields) -> dict:
    path = Path(sock_path) if sock_path else control_socket_path()
    if not path.exists():
        raise ControlUnavailable(f"control socket not found: {path}")
    payload = {"cmd": cmd, **fields}
    raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(path))
            s.sendall(raw)
            chunks = []
            while True:
                part = s.recv(65536)
                if not part:
                    break
                chunks.append(part)
                if b"\n" in part:
                    break
        line = b"".join(chunks).split(b"\n", 1)[0].decode("utf-8", "replace").strip()
        if not line:
            raise ControlUnavailable("empty response from daemon")
        return json.loads(line)
    except ControlUnavailable:
        raise
    except (OSError, TimeoutError, json.JSONDecodeError) as exc:
        raise ControlUnavailable(f"daemon unavailable: {exc}") from exc

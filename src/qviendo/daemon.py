"""v0 daemon stub: control socket with status/hotkey/stop commands.

This is not the v1 session loop; it exists so CLI subcommands and Sway's
`exec_always ... qviendo daemon --ensure` have a real, testable socket contract.
"""
from __future__ import annotations

import json
import os
import selectors
import signal
import socket
import time
from pathlib import Path

from .config import control_socket_path, ensure_runtime_dir
from .control import ControlUnavailable, request_daemon
from .overlay import OverlayClient
from .state import RuntimeStatus


def is_running(timeout: float = 0.4) -> bool:
    try:
        request_daemon("status", timeout=timeout)
        return True
    except ControlUnavailable:
        return False


def _overlay_state() -> str:
    client = OverlayClient(timeout=0.25)
    try:
        return "running" if client.ping(timeout=0.25) else "stopped"
    except Exception:
        return "stopped"


def run_daemon(ensure: bool = False) -> int:
    sock_path = control_socket_path()
    if ensure and is_running():
        return 0
    if sock_path.exists():
        # Stale socket (is_running was false) -> remove before binding.
        try:
            sock_path.unlink()
        except OSError:
            pass
    ensure_runtime_dir()
    status = RuntimeStatus(pid=os.getpid(), overlay=_overlay_state())

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    try:
        os.chmod(sock_path, 0o600)
    except OSError:
        pass
    server.listen(16)
    server.setblocking(False)

    stop = False
    sel = selectors.DefaultSelector()
    sel.register(server, selectors.EVENT_READ)

    def handle_signal(_signum, _frame):
        nonlocal stop
        stop = True

    old_int = signal.signal(signal.SIGINT, handle_signal)
    old_term = signal.signal(signal.SIGTERM, handle_signal)
    try:
        while not stop:
            events = sel.select(timeout=0.5)
            for key, _mask in events:
                try:
                    conn, _ = server.accept()
                except OSError:
                    continue
                with conn:
                    try:
                        conn.settimeout(1.0)
                        data = b""
                        while b"\n" not in data and len(data) < 16384:
                            part = conn.recv(4096)
                            if not part:
                                break
                            data += part
                        line = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
                        req = json.loads(line) if line else {}
                    except Exception:
                        req = {}
                    cmd = req.get("cmd")
                    reply: dict
                    if cmd == "status":
                        status.overlay = _overlay_state()
                        status.updated_at = time.time()
                        reply = {"ok": True, "daemon": "running", **status.to_dict()}
                    elif cmd == "hotkey":
                        arg = req.get("arg")
                        if arg == "mode":
                            status.mode = "voice" if status.mode == "text" else "text"
                        elif arg == "toggle":
                            status.state = "IDLE"
                        else:
                            reply = {"ok": False, "error": "hotkey arg must be toggle|mode"}
                            reply["daemon"] = "running"
                            conn.sendall((json.dumps(reply) + "\n").encode())
                            continue
                        status.updated_at = time.time()
                        reply = {
                            "ok": True,
                            "daemon": "running",
                            "hotkey": arg,
                            **status.to_dict(),
                        }
                    elif cmd == "stop":
                        status.state = "ABORTED"
                        status.updated_at = time.time()
                        reply = {"ok": True, "daemon": "running", "stopped": True, **status.to_dict()}
                        stop = True
                    else:
                        reply = {"ok": False, "daemon": "running", "error": f"unknown cmd {cmd!r}"}
                    try:
                        conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode())
                    except OSError:
                        pass
    finally:
        sel.close()
        try:
            server.close()
        except OSError:
            pass
        try:
            sock_path.unlink()
        except OSError:
            pass
        signal.signal(signal.SIGINT, old_int)
        signal.signal(signal.SIGTERM, old_term)
    return 0


__all__ = ["is_running", "run_daemon"]

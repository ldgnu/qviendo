"""GTK4 + gtk4-layer-shell interactive overlay (v1b).

Surfaces (all layer-shell OVERLAY layer, namespaced qviendo-*):
  * HUD (top-right, passthrough): session state, model ``say``, active model,
    brief instruction and live voice transcript (listening/transcribing).
  * Interactive panel (bottom-left, on-demand keyboard): text entry that sends
    ``do`` to the daemon control socket, Stop button (``stop``), status and
    real voice mode indicator; ``show_panel`` focuses the entry (Ctrl+Space in
    text mode), ``hide_panel`` hides it again.
  * Confirmation modal (centered, blocking): question, reason, readable
    proposed action, Approve/Deny buttons and 30 s countdown (timeout = deny).
    The overlay only displays/returns the human decision; the controller never
    executes anything while it is waiting.
  * Annotation surface (fullscreen, transparent + passthrough): draws
    ``annotate`` actions (circle/arrow/text) with TTL; never moves the real
    pointer and is hidden by the capture handshake.

Socket protocol (``$XDG_RUNTIME_DIR/qviendo/overlay.sock``), legacy plain-text
commands kept for compatibility plus one-line JSON commands; see
``docs/overlay-protocol.md``.

Gtk4LayerShell is imported lazily. If the typelib is missing, ``--check``
reports what is missing and normal mode fails with an explicit instruction.
``--dev`` runs a clearly-labelled plain GTK4 window fallback for development
ONLY (it is NOT layer-shell and does not claim to be click-through).
"""
from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import select
import socket
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .config import ensure_runtime_dir, overlay_socket_path
from .theme import HEX_CSS, HEX_PALETTE, apply_theme, reset_theme_cache

logger = logging.getLogger(__name__)

LAYER_SHELL_INSTRUCTION = (
    "Instalar gui-libs/gtk4-layer-shell (typelib Gtk4LayerShell 1.0) y reintentar; "
    "mientras tanto usar `qviendo overlay --dev` solo para desarrollo."
)


class OverlayUnavailable(RuntimeError):
    """GTK4 / Gtk4LayerShell is missing or overlay cannot start."""


class OverlayProtocolError(RuntimeError):
    """Socket protocol / handshake failure."""


class OverlayHandshakeError(OverlayProtocolError):
    """The overlay did not acknowledge hide/show in time."""


def detect_window_backend(env: dict | None = None, prefer: str | None = None) -> str:
    """Select ``layer-shell`` (Wayland) or ``gtk-x11`` (X11/i3)."""
    if prefer in ("layer-shell", "gtk-x11"):
        return str(prefer)
    src = os.environ if env is None else env
    gdk_backend = str(src.get("GDK_BACKEND", "")).lower()
    if "x11" in gdk_backend.split(","):
        return "gtk-x11"
    if "wayland" in gdk_backend.split(",") and src.get("WAYLAND_DISPLAY"):
        return "layer-shell"
    if str(src.get("XDG_SESSION_TYPE", "")).lower() == "x11":
        return "gtk-x11"
    if src.get("I3SOCK"):
        return "gtk-x11"
    if src.get("WAYLAND_DISPLAY"):
        return "layer-shell"
    if src.get("DISPLAY"):
        return "gtk-x11"
    return "layer-shell"


def annotations_available_for(backend: str, display=None) -> bool:
    """Wayland/dev always supports annotations; gtk-x11 needs a compositor."""
    if backend != "gtk-x11":
        return True
    if display is None:
        return False
    try:
        return bool(display.is_composited())
    except Exception:
        return False


def check_overlay(backend: str | None = None) -> dict:
    """Check GTK4 and backend availability without importing them at module load."""
    chosen = backend if backend in ("layer-shell", "gtk-x11") else detect_window_backend()
    result: dict = {
        "backend": chosen,
        "gtk4": {"available": False, "error": None},
        "gtk4_layer_shell": {"available": False, "error": None},
        "gdkx11": {"available": False, "error": None},
        "ready": False,
        "missing": [],
        "instruction": LAYER_SHELL_INSTRUCTION,
    }
    try:
        import gi  # type: ignore

        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gtk  # type: ignore  # noqa: F401

        result["gtk4"]["available"] = True
    except Exception as exc:  # pragma: no cover - depends on system GI
        result["gtk4"]["error"] = str(exc)
        result["missing"].append("gtk4/PyGObject")
    try:
        import gi  # type: ignore

        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell  # type: ignore  # noqa: F401

        result["gtk4_layer_shell"]["available"] = True
    except Exception as exc:  # pragma: no cover - depends on system GI
        result["gtk4_layer_shell"]["error"] = str(exc)
        if chosen == "layer-shell":
            result["missing"].append("Gtk4LayerShell typelib (gui-libs/gtk4-layer-shell)")
    try:
        import gi  # type: ignore

        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11  # type: ignore  # noqa: F401

        result["gdkx11"]["available"] = True
    except Exception as exc:  # pragma: no cover - depends on system GI
        result["gdkx11"]["error"] = str(exc)
        if chosen == "gtk-x11":
            result["missing"].append("GdkX11 (GTK4 X11 backend)")
    if chosen == "layer-shell":
        result["ready"] = bool(
            result["gtk4"]["available"] and result["gtk4_layer_shell"]["available"]
        )
        result["instruction"] = LAYER_SHELL_INSTRUCTION
    else:
        result["ready"] = bool(result["gtk4"]["available"] and result["gdkx11"]["available"])
        result["instruction"] = (
            "Instalar GTK4 con backend X11 (GdkX11) y ejecutar el overlay con "
            "DISPLAY=:0 / GDK_BACKEND=x11; el overlay i3 no usa layer-shell."
        )
    return result


# --- annotations (pure Python, unit-testable) --------------------------------

class AnnotationStore:
    """In-memory annotations with TTL (seconds, monotonic clock)."""

    def __init__(self, clock: Callable[[], float] | None = None, max_items: int = 20) -> None:
        self.clock = clock or time.monotonic
        self.max_items = max(1, int(max_items))
        self._items: list[dict] = []
        self._lock = threading.Lock()

    def add(self, annotation: dict, *, frame_width: float | None = None,
            frame_height: float | None = None, now: float | None = None) -> dict:
        now = self.clock() if now is None else now
        ttl_ms = int(annotation.get("ttl_ms", 1500) or 1500)
        ttl_ms = max(100, min(30000, ttl_ms))
        item = {
            "id": uuid.uuid4().hex[:12],
            "shape": annotation.get("shape") or "circle",
            "x": float(annotation.get("x", 0) or 0),
            "y": float(annotation.get("y", 0) or 0),
            "r": float(annotation.get("r", 24) or 24),
            "to": list(annotation.get("to") or []),
            "label": str(annotation.get("label") or "")[:80],
            "ttl_ms": ttl_ms,
            "frame_w": float(frame_width) if frame_width else None,
            "frame_h": float(frame_height) if frame_height else None,
            "expires_at": now + ttl_ms / 1000.0,
        }
        with self._lock:
            while len(self._items) >= self.max_items:
                self._items.pop(0)
            self._items.append(item)
        return item

    def active(self, now: float | None = None) -> list[dict]:
        now = self.clock() if now is None else now
        with self._lock:
            self._items = [it for it in self._items if it["expires_at"] > now]
            return [dict(it) for it in self._items]

    def prune(self, now: float | None = None) -> int:
        now = self.clock() if now is None else now
        with self._lock:
            before = len(self._items)
            self._items = [it for it in self._items if it["expires_at"] > now]
            return before - len(self._items)

    def clear(self) -> int:
        with self._lock:
            n = len(self._items)
            self._items = []
            return n

    def count(self) -> int:
        with self._lock:
            return len(self._items)


# --- socket client -----------------------------------------------------------

class OverlayClient:
    """Client side of the capture/daemon <-> overlay protocol (no GTK)."""

    def __init__(self, socket_path: Path | str | None = None, timeout: float = 1.5) -> None:
        self.socket_path = Path(socket_path) if socket_path else overlay_socket_path()
        self.timeout = float(timeout)

    def _command(self, line: str, timeout: float | None = None) -> str:
        timeout = self.timeout if timeout is None else float(timeout)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                s.connect(str(self.socket_path))
                s.sendall((line + "\n").encode())
                data = b""
                while b"\n" not in data:
                    chunk = s.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                reply = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
        except (OSError, TimeoutError) as exc:
            raise OverlayHandshakeError(f"overlay socket error ({self.socket_path}): {exc}") from exc
        if not reply:
            raise OverlayHandshakeError("empty reply from overlay")
        return reply

    def _json_command(self, payload: dict, timeout: float | None = None) -> dict:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        reply = self._command(line, timeout=timeout)
        if reply.startswith("{"):
            try:
                obj = json.loads(reply)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError as exc:
                raise OverlayHandshakeError(f"invalid overlay JSON reply: {exc}") from exc
        if reply.startswith("OK"):
            return {"reply": "ok"}
        raise OverlayHandshakeError(f"unexpected overlay reply {reply!r}")

    def ping(self, timeout: float | None = None) -> bool:
        try:
            return self._command("ping", timeout=timeout) == "PONG"
        except OverlayHandshakeError:
            return False

    def hide(self, seq: int, timeout: float | None = None) -> None:
        reply = self._command(f"hide {seq}", timeout=timeout)
        if reply != f"ACK {seq}":
            raise OverlayHandshakeError(f"expected ACK {seq}, got {reply!r}")

    def show(self, timeout: float | None = None) -> None:
        reply = self._command("show", timeout=timeout)
        if reply not in ("OK", "SHOWN"):
            raise OverlayHandshakeError(f"unexpected show reply {reply!r}")

    def _json_ok(self, payload: dict, timeout: float | None = None) -> bool:
        try:
            reply = self._json_command(payload, timeout=timeout or 0.3)
            return str(reply.get("reply", "")).lower() == "ok"
        except OverlayHandshakeError:
            return False

    @staticmethod
    def _valid_label_coords(annotation: dict) -> bool:
        if not isinstance(annotation, dict):
            return False
        x = annotation.get("x")
        y = annotation.get("y")
        for v in (x, y):
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                return False
            if not math.isfinite(float(v)) or abs(float(v)) > 100000.0:
                return False
        to = annotation.get("to")
        if to is not None:
            if not isinstance(to, (list, tuple)) or len(to) != 2:
                return False
            for v in to:
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    return False
                if not math.isfinite(float(v)) or abs(float(v)) > 100000.0:
                    return False
        return True

    def notify(self, kind: str, timeout: float | None = None) -> bool:
        return self._json_ok({"cmd": "notify", "kind": kind}, timeout=timeout)

    def state(self, timeout: float | None = None, **fields) -> bool:
        return self._json_ok({"cmd": "state", **fields}, timeout=timeout)

    def annotate(self, annotation: dict, *, frame_width: float | None = None,
                 frame_height: float | None = None, timeout: float | None = None) -> bool:
        if not self._valid_label_coords(annotation):
            return False
        return self._json_ok(
            {
                "cmd": "annotate",
                "annotation": annotation,
                "frame_width": frame_width,
                "frame_height": frame_height,
            },
            timeout=timeout,
        )

    def clear(self, timeout: float | None = None) -> bool:
        return self._json_ok({"cmd": "clear"}, timeout=timeout)

    def hide_ui(self, timeout: float | None = None) -> bool:
        """Hide HUD/panel/modal but keep TTL annotations visible."""
        return self._json_ok({"cmd": "hide_ui"}, timeout=timeout)

    def show_panel(self, timeout: float | None = None) -> bool:
        """Show the interactive text panel and focus its entry."""
        return self._json_ok({"cmd": "show_panel"}, timeout=timeout)

    def hide_panel(self, timeout: float | None = None) -> bool:
        """Hide the interactive text panel (HUD stays visible)."""
        return self._json_ok({"cmd": "hide_panel"}, timeout=timeout)

    def request_confirm(
        self,
        confirm_id: str,
        question: str | None,
        reason: str,
        proposed: dict | None,
        *,
        timeout: float = 30.0,
        cancel_event=None,
    ) -> str:
        """Send a modal confirmation and wait in <=50 ms slices.

        Returns ``approve``, ``deny`` or ``timeout``. Raises
        ``OverlayHandshakeError`` only if the overlay could not be reached or
        the modal connection broke before a decision.
        """
        payload = {
            "cmd": "confirm",
            "id": str(confirm_id),
            "question": str(question or "¿Confirmás esta acción?"),
            "reason": str(reason or ""),
            "proposed": proposed if isinstance(proposed, dict) else {},
            "timeout_s": float(timeout),
        }
        raw = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        deadline = time.monotonic() + max(0.0, float(timeout))
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except OSError as exc:
            raise OverlayHandshakeError(f"overlay socket error: {exc}") from exc
        try:
            s.settimeout(0.5)
            s.connect(str(self.socket_path))
            s.sendall(raw)
            data = b""
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return "deny"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return "timeout"
                s.settimeout(min(0.05, remaining))
                try:
                    chunk = s.recv(4096)
                except (socket.timeout, TimeoutError):
                    continue
                except OSError as exc:
                    raise OverlayHandshakeError(f"overlay confirm socket error: {exc}") from exc
                if not chunk:
                    break
                data += chunk
                if b"\n" in data:
                    break
            line = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
        finally:
            try:
                s.close()
            except OSError:
                pass
        if not line:
            raise OverlayHandshakeError("empty confirm reply from overlay")
        decision = None
        if line.startswith("{"):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    decision = obj.get("decision")
            except json.JSONDecodeError:
                decision = None
        elif line.startswith("confirm_result"):
            parts = line.split()
            if len(parts) >= 3:
                decision = parts[2]
        if decision in ("approve", "deny", "timeout"):
            return str(decision)
        raise OverlayHandshakeError(f"unexpected confirm reply {line!r}")


# --- socket server -----------------------------------------------------------

class OverlayCommandServer(threading.Thread):
    """Small AF_UNIX line server used by the GTK overlay (pure Python, testable).

    Legacy plain commands: ping, status, hide <seq>, show.
    JSON-line commands: confirm, notify, state, annotate, clear.
    Each client connection is handled in a short-lived worker thread so a
    blocking modal confirmation never stalls hide/show/clear/stop.
    """

    def __init__(
        self,
        socket_path: Path | str,
        on_hide: Callable[[int], bool],
        on_show: Callable[[], bool],
        on_status: Callable[[], dict] | None = None,
        *,
        on_confirm: Callable[..., str] | None = None,
        on_notify: Callable[[str], bool] | None = None,
        on_state: Callable[[dict], bool] | None = None,
        on_annotate: Callable[[dict], bool] | None = None,
        on_clear: Callable[[], bool] | None = None,
        on_hide_ui: Callable[[], bool] | None = None,
        on_show_panel: Callable[[], bool] | None = None,
        on_hide_panel: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(name="qviendo-overlay-socket", daemon=True)
        self.socket_path = Path(socket_path)
        self.on_hide = on_hide
        self.on_show = on_show
        self.on_status = on_status
        self.on_confirm = on_confirm
        self.on_notify = on_notify
        self.on_state = on_state
        self.on_annotate = on_annotate
        self.on_clear = on_clear
        self.on_hide_ui = on_hide_ui
        self.on_show_panel = on_show_panel
        self.on_hide_panel = on_hide_panel
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._workers: list[threading.Thread] = []

    def prepare(self) -> None:
        parent = self.socket_path.parent
        created = not parent.exists()
        parent.mkdir(parents=True, exist_ok=True)
        if created:
            try:
                parent.chmod(0o700)
            except OSError:
                pass
        if self.socket_path.exists():
            # Remove only a stale socket (an alive overlay answers ping).
            probe = OverlayClient(self.socket_path, timeout=0.3)
            if probe.ping():
                raise OverlayUnavailable(f"overlay already listening at {self.socket_path}")
            try:
                self.socket_path.unlink()
            except FileNotFoundError:
                pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.socket_path))
        try:
            os.chmod(self.socket_path, 0o600)
        except OSError:
            pass
        sock.listen(16)
        sock.settimeout(0.25)
        self._sock = sock

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        try:
            self.socket_path.unlink()
        except OSError:
            pass

    def run(self) -> None:  # pragma: no cover - exercised manually / integration
        if self._sock is None:
            try:
                self.prepare()
            except OSError:
                return
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()  # type: ignore[union-attr]
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(
                target=self._serve_conn,
                args=(conn,),
                name="qviendo-overlay-conn",
                daemon=True,
            )
            self._workers.append(t)
            t.start()
        for t in self._workers:
            t.join(timeout=0.2)

    def _serve_conn(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(3.0)
                data = b""
                while b"\n" not in data and len(data) < 65536:
                    part = conn.recv(4096)
                    if not part:
                        break
                    data += part
                line = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
                reply = self._dispatch(line, conn)
                try:
                    conn.sendall((reply + "\n").encode())
                except OSError:
                    pass
            except Exception as exc:  # never kill the UI loop for a bad client
                try:
                    conn.sendall((json.dumps({"reply": "error", "error": str(exc)}, ensure_ascii=False) + "\n").encode())
                except OSError:
                    pass

    def _dispatch(self, line: str, conn: socket.socket) -> str:
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                return json.dumps({"reply": "error", "error": "invalid json"})
            if not isinstance(obj, dict):
                return json.dumps({"reply": "error", "error": "json object required"})
            return self._handle_json(obj, conn)
        return self._handle(line)

    @staticmethod
    def _clean_str(value, max_len: int) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            try:
                value = str(value)
            except Exception:
                value = ""
        return value[:max_len]

    @staticmethod
    def _clean_number(value, *, min_value=None, max_value=None):
        if isinstance(value, bool):
            return None
        if not isinstance(value, (int, float)):
            return None
        try:
            import math

            v = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(v):
            return None
        if min_value is not None and v < min_value:
            return None
        if max_value is not None and v > max_value:
            return None
        return v

    def _sanitize_annotation(self, ann: dict) -> dict:
        if not isinstance(ann, dict):
            raise ValueError("annotation object required")
        shape = ann.get("shape")
        if shape not in ("circle", "arrow", "text"):
            raise ValueError("invalid shape")
        x = self._clean_number(ann.get("x"))
        y = self._clean_number(ann.get("y"))
        if x is None or y is None:
            raise ValueError("x and y must be finite numbers")
        out: dict = {"type": "annotate", "shape": shape, "x": x, "y": y}
        if "r" in ann:
            r = self._clean_number(ann.get("r"), min_value=1, max_value=1000)
            if r is None:
                raise ValueError("r must be a number in 1..1000")
            out["r"] = r
        if shape == "arrow" or "to" in ann:
            to = ann.get("to")
            if not isinstance(to, (list, tuple)) or len(to) != 2:
                raise ValueError("to must be a [x, y] pair")
            tx = self._clean_number(to[0])
            ty = self._clean_number(to[1])
            if tx is None or ty is None:
                raise ValueError("to coordinates must be finite numbers")
            out["to"] = [tx, ty]
        if "label" in ann:
            if not isinstance(ann.get("label"), str):
                raise ValueError("label must be a string")
            out["label"] = ann["label"][:80]
        if "ttl_ms" in ann:
            ttl = ann.get("ttl_ms")
            if isinstance(ttl, bool) or not isinstance(ttl, int) or not (100 <= ttl <= 30000):
                raise ValueError("ttl_ms must be an integer 100..30000")
            out["ttl_ms"] = ttl
        return out

    def _sanitize_state(self, obj: dict) -> dict:
        out: dict = {}
        if "state" in obj:
            out["state"] = self._clean_str(obj.get("state"), 64)
        if "reason" in obj:
            out["reason"] = self._clean_str(obj.get("reason"), 500)
        if "say" in obj:
            out["say"] = self._clean_str(obj.get("say"), 2000)
        if "heard_text" in obj:
            out["heard_text"] = self._clean_str(obj.get("heard_text"), 2000)
        if "active_model" in obj:
            out["active_model"] = self._clean_str(obj.get("active_model"), 200)
        if "instruction" in obj:
            out["instruction"] = self._clean_str(obj.get("instruction"), 500)
        if "run_mode" in obj:
            out["run_mode"] = self._clean_str(obj.get("run_mode"), 32)
        if "capture_mode" in obj:
            out["capture_mode"] = self._clean_str(obj.get("capture_mode"), 16)
        if "mode" in obj:
            out["mode"] = self._clean_str(obj.get("mode"), 16)
        for key in ("listening", "transcribing"):
            if key in obj:
                if isinstance(obj.get(key), bool):
                    out[key] = bool(obj.get(key))
        if "transcript" in obj:
            out["transcript"] = self._clean_str(obj.get("transcript"), 2000)
        for key in ("actions", "model_calls"):
            if key in obj:
                v = obj.get(key)
                if isinstance(v, bool) or not isinstance(v, int):
                    raise ValueError(f"{key} must be an integer")
                out[key] = max(0, min(int(v), 1_000_000))
        return out

    def _handle_json(self, obj: dict, conn: socket.socket) -> str:
        cmd = obj.get("cmd")
        if cmd == "confirm":
            if self.on_confirm is None:
                return json.dumps({"reply": "error", "error": "confirm unsupported"})
            cid = self._clean_str(obj.get("id"), 128)
            question = self._clean_str(obj.get("question"), 500)
            reason = self._clean_str(obj.get("reason"), 500)
            proposed = obj.get("proposed") or {}
            if not isinstance(proposed, dict):
                return json.dumps({"reply": "error", "error": "proposed must be an object"})
            try:
                timeout_s = float(obj.get("timeout_s", 30.0))
            except (TypeError, ValueError):
                timeout_s = 30.0
            if timeout_s != timeout_s or timeout_s < 0:
                timeout_s = 30.0
            timeout_s = min(timeout_s, 300.0)
            cancel_event = threading.Event()
            done_event = threading.Event()

            def watch_client() -> None:
                # Client disconnect (e.g. stop/cancel) closes the modal.
                while not done_event.is_set() and not cancel_event.is_set():
                    try:
                        ready, _, _ = select.select([conn], [], [], 0.05)
                    except (OSError, ValueError):
                        cancel_event.set()
                        return
                    if not ready:
                        continue
                    try:
                        chunk = conn.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
                    except BlockingIOError:
                        continue
                    except OSError:
                        cancel_event.set()
                        return
                    if not chunk:
                        cancel_event.set()
                        return

            watcher = threading.Thread(target=watch_client, name="qviendo-confirm-watch", daemon=True)
            watcher.start()
            try:
                decision = self.on_confirm(
                    cid,
                    question,
                    reason,
                    proposed,
                    timeout_s,
                    cancel_event=cancel_event,
                )
            except Exception as exc:  # noqa: BLE001
                decision = "deny"
                logger.warning("confirm handler failed: %s", exc)
            finally:
                done_event.set()
                watcher.join(timeout=0.1)
            if decision not in ("approve", "deny", "timeout"):
                decision = "deny"
            return json.dumps(
                {"reply": "confirm_result", "id": cid, "decision": decision},
                ensure_ascii=False,
            )
        if cmd == "notify":
            kind = self._clean_str(obj.get("kind") or obj.get("type") or "", 64)
            if self.on_notify is None:
                return json.dumps({"reply": "error", "error": "notify unsupported"})
            ok = bool(self.on_notify(kind))
            return json.dumps({"reply": "ok" if ok else "error"})
        if cmd == "state":
            if self.on_state is None:
                return json.dumps({"reply": "error", "error": "state unsupported"})
            try:
                clean = self._sanitize_state(obj)
            except ValueError as exc:
                return json.dumps({"reply": "error", "error": str(exc)})
            ok = bool(self.on_state(clean))
            return json.dumps({"reply": "ok" if ok else "error"})
        if cmd == "annotate":
            if self.on_annotate is None:
                return json.dumps({"reply": "error", "error": "annotate unsupported"})
            ann = obj.get("annotation")
            if not isinstance(ann, dict):
                return json.dumps({"reply": "error", "error": "annotation object required"})
            try:
                clean_ann = self._sanitize_annotation(ann)
            except ValueError as exc:
                return json.dumps({"reply": "error", "error": f"invalid annotation: {exc}"})
            fw = self._clean_number(obj.get("frame_width"), min_value=1, max_value=100000)
            fh = self._clean_number(obj.get("frame_height"), min_value=1, max_value=100000)
            payload = {
                "annotation": clean_ann,
                "frame_width": fw,
                "frame_height": fh,
            }
            ok = bool(self.on_annotate(payload))
            return json.dumps({"reply": "ok" if ok else "error"})
        if cmd == "clear":
            if self.on_clear is None:
                return json.dumps({"reply": "error", "error": "clear unsupported"})
            ok = bool(self.on_clear())
            return json.dumps({"reply": "ok" if ok else "error"})
        if cmd == "hide_ui":
            if self.on_hide_ui is None:
                return json.dumps({"reply": "error", "error": "hide_ui unsupported"})
            ok = bool(self.on_hide_ui())
            return json.dumps({"reply": "ok" if ok else "error"})
        if cmd == "show_panel":
            if self.on_show_panel is None:
                return json.dumps({"reply": "error", "error": "show_panel unsupported"})
            ok = bool(self.on_show_panel())
            return json.dumps({"reply": "ok" if ok else "error"})
        if cmd == "hide_panel":
            if self.on_hide_panel is None:
                return json.dumps({"reply": "error", "error": "hide_panel unsupported"})
            ok = bool(self.on_hide_panel())
            return json.dumps({"reply": "ok" if ok else "error"})
        if cmd == "ping":
            return "PONG"
        if cmd == "hide":
            try:
                seq = int(obj.get("seq", 0))
            except (TypeError, ValueError):
                return json.dumps({"reply": "error", "error": "invalid seq"})
            ok = bool(self.on_hide(seq))
            return f"ACK {seq}" if ok else f"ERR hide_timeout {seq}"
        if cmd == "show":
            ok = bool(self.on_show())
            return "OK" if ok else "ERR show_timeout"
        if cmd == "status" and self.on_status is not None:
            return json.dumps(self.on_status(), ensure_ascii=False)
        return json.dumps({"reply": "error", "error": f"unknown command {cmd!r}"})

    def _handle(self, line: str) -> str:
        parts = line.split()
        if not parts:
            return "ERR empty"
        cmd = parts[0]
        if cmd == "ping":
            return "PONG"
        if cmd == "status" and self.on_status is not None:
            return json.dumps(self.on_status(), ensure_ascii=False)
        if cmd == "hide":
            if len(parts) != 2:
                return "ERR usage: hide <seq>"
            try:
                seq = int(parts[1])
            except ValueError:
                return "ERR invalid seq"
            try:
                ok = bool(self.on_hide(seq))
            except Exception as exc:
                return f"ERR hide_failed {exc}"
            return f"ACK {seq}" if ok else f"ERR hide_timeout {seq}"
        if cmd == "show":
            try:
                ok = bool(self.on_show())
            except Exception as exc:
                return f"ERR show_failed {exc}"
            return "OK" if ok else "ERR show_timeout"
        if cmd == "notify":
            if self.on_notify is not None:
                kind = " ".join(parts[1:])[:64]
                ok = bool(self.on_notify(kind))
                return "OK" if ok else "ERR notify_failed"
        if cmd == "clear":
            if self.on_clear is not None:
                ok = bool(self.on_clear())
                return "OK" if ok else "ERR clear_failed"
        return f"ERR unknown command {cmd}"


# --- GTK4 / layer-shell implementation (all imports lazy) -------------------

def _set_input_region_empty(window) -> bool:
    """Set an empty input region (pointer click-through) via GDK/cairo GI.

    GTK4 exposes ``Gdk.Surface.set_input_region(cairo.Region)``; an empty
    cairo.Region means no pointer events reach the surface.
    """
    try:
        import cairo  # type: ignore

        surface = window.get_surface()
        if surface is None:
            return False
        surface.set_input_region(cairo.Region())
        return True
    except Exception:
        return False


def _set_input_region_normal(window) -> bool:
    """Restore the default (full-window) input region."""
    try:
        surface = window.get_surface()
        if surface is None:
            return False
        surface.set_input_region(None)
        return True
    except Exception:
        return False


def apply_input_regions(targets) -> list:
    """Apply input regions for targets [(window, empty, key, flags), ...].

    Returns the list of targets still pending (surface not yet mapped or call
    failed) so the caller can retry via GLib timeout. Pure logic over the
    window objects (easily unit-tested with fakes, no GTK needed).
    """
    pending = []
    for window, empty, key, flags in targets:
        if window is None or window.get_surface() is None:
            flags[key] = False
            pending.append((window, empty, key, flags))
            continue
        ok = _set_input_region_empty(window) if empty else _set_input_region_normal(window)
        flags[key] = bool(ok)
        if not ok:
            pending.append((window, empty, key, flags))
    return pending


def _require_gtk(with_layer_shell: bool, require_x11: bool = False):
    try:
        import gi  # type: ignore

        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        if require_x11:
            gi.require_version("GdkX11", "4.0")
            from gi.repository import GdkX11 as _GdkX11  # type: ignore  # noqa: F401
        from gi.repository import Gdk, Gio, GLib, Gtk  # type: ignore
    except Exception as exc:
        raise OverlayUnavailable(f"GTK4 no disponible: {exc}") from exc
    layer = None
    if with_layer_shell:
        try:
            gi.require_version("Gtk4LayerShell", "1.0")
            from gi.repository import Gtk4LayerShell as layer  # type: ignore
        except Exception as exc:
            raise OverlayUnavailable(
                f"Gtk4LayerShell no importable: {exc}. {LAYER_SHELL_INSTRUCTION}"
            ) from exc
    return Gtk, Gdk, GLib, Gio, layer


def _format_proposed(action: dict) -> str:
    """Human-readable summary of a proposed action for the confirm modal."""
    if not isinstance(action, dict):
        return str(action)[:500]
    atype = action.get("type") or "?"
    if atype in ("click", "double_click", "right_click"):
        return f"{atype} en ({action.get('x')}, {action.get('y')}) botón {action.get('button', 'left')}"
    if atype == "drag":
        return f"drag de {action.get('from')} a {action.get('to')}"
    if atype == "scroll":
        return f"scroll {action.get('direction')} x{action.get('amount')} en ({action.get('x')}, {action.get('y')})"
    if atype == "type_text":
        text = str(action.get("text") or "")
        return f"type_text: {text[:200]!r}"
    if atype == "press_key":
        return f"press_key: {action.get('keys')}" + (
            f" (target: {action.get('target')})" if action.get("target") else ""
        )
    if atype == "wait":
        return f"wait {action.get('ms')} ms"
    try:
        return json.dumps(action, ensure_ascii=False)[:500]
    except Exception:
        return str(action)[:500]


def _preload_layer_shell() -> None:
    """Load libgtk4-layer-shell BEFORE libwayland-client (link-order requirement).

    gtk4-layer-shell refuses to initialize layer surfaces if libwayland-client
    was loaded first (common through PyGObject). Loading it with RTLD_GLOBAL
    before importing Gtk/Gdk is the Python equivalent of LD_PRELOAD.
    """
    for name in ("libgtk4-layer-shell.so.0", "libgtk4-layer-shell.so"):
        try:
            ctypes.CDLL(name, mode=ctypes.RTLD_GLOBAL)
            return
        except OSError:
            continue


def select_overlay_backend(
    dev: bool = False,
    backend: str | None = None,
    env: dict | None = None,
) -> dict:
    """Pure backend selection for run_overlay/tests.

    ``--dev`` on Wayland uses native GTK Wayland without layer-shell (does NOT
    force gtk-x11/GDK_BACKEND); gtk-x11 is chosen only on X11 session, when
    requested explicitly, or for --dev on non-Wayland with DISPLAY.
    """
    src = os.environ if env is None else env
    explicit = backend in ("layer-shell", "gtk-x11")
    if explicit:
        chosen = str(backend)
    elif dev:
        chosen = "gtk-dev" if src.get("WAYLAND_DISPLAY") else "gtk-x11"
    else:
        chosen = detect_window_backend(src)
    if dev and chosen == "layer-shell":
        chosen = "gtk-dev" if src.get("WAYLAND_DISPLAY") else "gtk-x11"
    use_layer_shell = chosen == "layer-shell"
    if use_layer_shell:
        label = "layer-shell"
    elif chosen == "gtk-x11":
        label = "gtk-x11"
    else:
        label = "gtk-dev"
    return {
        "backend": chosen,
        "label": label,
        "use_layer_shell": use_layer_shell,
        "require_x11": chosen == "gtk-x11",
        "force_gdk_x11": chosen == "gtk-x11",
    }


def run_overlay(
    dev: bool = False,
    socket_path: Path | str | None = None,
    backend: str | None = None,
) -> int:
    """Run the overlay GTK main loop (layer-shell Wayland or gtk-x11 for i3)."""
    selected = select_overlay_backend(dev=dev, backend=backend)
    use_layer_shell = bool(selected["use_layer_shell"])
    backend_label = str(selected["label"])
    if selected["force_gdk_x11"]:
        os.environ["GDK_BACKEND"] = "x11"
    if use_layer_shell:
        _preload_layer_shell()
    Gtk, Gdk, GLib, Gio, layer = _require_gtk(
        with_layer_shell=use_layer_shell, require_x11=bool(selected["require_x11"])
    )
    sock_path = Path(socket_path) if socket_path else overlay_socket_path()
    if not dev:
        ensure_runtime_dir()

    class OverlayUI:
        def __init__(self, app) -> None:
            self.app = app
            self.status_text = "IDLE"
            self.state = "IDLE"
            self.run_mode = "drive"
            self.capture_mode = "output"
            self.say_text = ""
            self.model_text = ""
            self.instruction_text = ""
            self.notice_text = ""
            self.mode = "text"
            self.hidden = False
            self._paused_hint_active = False
            self.panel_open = True
            self._click_through_warned = False
            self._input_regions = {
                "hud_empty": False,
                "annotations_empty": False,
                "panel_normal": False,
                "modal_normal": False,
            }
            self._input_retry_scheduled = False
            self._main_thread = threading.current_thread()
            self._events: dict[int, threading.Event] = {}
            self.annotations = AnnotationStore()
            try:
                display = Gdk.Display.get_default()
            except Exception:
                display = None
            self.annotations_available = annotations_available_for(backend_label, display)
            if not self.annotations_available:
                logger.warning(
                    "Overlay gtk-x11 sin compositor (is_composited=False): "
                    "anotaciones deshabilitadas (annotate se acepta pero no se dibuja)."
                )
            self._annotations_warned = False
            self._partial: dict = {}
            self._confirm_lock = threading.Lock()
            self._active_confirm: dict | None = None
            self._mode_display = {"text": "texto", "voice": "voz"}
            self._listening = False
            self._transcribing = False
            self.transcript_text = ""
            self._last_poll_error = None
            self._last_status_hash = None

            try:
                apply_theme(Gtk, Gdk)
            except Exception as exc:  # noqa: BLE001
                logger.warning("no se pudo aplicar tema Hex: %s", type(exc).__name__)

            # --- HUD ---
            self.hud = Gtk.Window(application=app)
            self.panel = Gtk.Window(application=app)
            self.modal = Gtk.Window(application=app)
            self.annotation_window = Gtk.Window(application=app)
            for _w in (self.hud, self.panel, self.modal, self.annotation_window):
                _w.add_css_class("hex-window")
            self.hud.set_title("qviendo-overlay-hud" + (" — DEV" if dev else ""))
            self.panel.set_title("qviendo-overlay-panel" + (" — DEV" if dev else ""))
            self.modal.set_title("qviendo-overlay-modal" + (" — DEV" if dev else ""))
            self.annotation_window.set_title("qviendo-overlay-annotations")
            for _w in (self.hud, self.panel, self.modal, self.annotation_window):
                try:
                    _w.connect("map", self._on_window_map)
                except Exception:
                    pass
                if not use_layer_shell:
                    try:
                        _w.set_decorated(False)
                    except Exception:
                        pass

            self.hud_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            self.hud_box.add_css_class("hex-card")
            self.hud_box.add_css_class("hex-hud")
            hud_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.status_dot = Gtk.Label(label="●")
            self.status_dot.add_css_class("hex-dot")
            self.status_dot.add_css_class("hex-dot-idle")
            self.state_label = Gtk.Label(label="qviendo · IDLE")
            self.state_label.add_css_class("hex-title")
            self.model_label = Gtk.Label(label="")
            self.model_label.add_css_class("hex-muted")
            self.model_label.set_hexpand(True)
            self.model_label.set_halign(Gtk.Align.END)
            hud_header.append(self.status_dot)
            hud_header.append(self.state_label)
            hud_header.append(self.model_label)
            self.hud_box.append(hud_header)
            self.say_label = Gtk.Label(label="")
            self.say_label.add_css_class("hex-subtitle")
            self.say_label.set_wrap(True)
            self.say_label.set_max_width_chars(48)
            self.say_label.set_xalign(0.0)
            self.hud_box.append(self.say_label)
            self.instruction_label = Gtk.Label(label="")
            self.instruction_label.add_css_class("hex-muted")
            self.instruction_label.set_wrap(True)
            self.instruction_label.set_max_width_chars(48)
            self.instruction_label.set_xalign(0.0)
            self.hud_box.append(self.instruction_label)
            self.chip_label = Gtk.Label(label="modo: texto · voz: modo texto")
            self.chip_label.add_css_class("hex-chip")
            self.chip_label.set_halign(Gtk.Align.START)
            self.hud_box.append(self.chip_label)
            self.notice_label = Gtk.Label(label="")
            self.notice_label.add_css_class("hex-notice")
            self.notice_label.set_wrap(True)
            self.notice_label.set_max_width_chars(48)
            self.notice_label.set_xalign(0.0)
            self.hud_box.append(self.notice_label)
            holder_hud = self.hud_box
            if not use_layer_shell:
                banner = Gtk.Label(label="GTK-X11 — sin layer-shell")
                banner.add_css_class("hex-banner")
                wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                wrap.append(banner)
                wrap.append(self.hud_box)
                holder_hud = wrap
            self.hud.set_child(holder_hud)
            self.hud_box.set_can_target(False)
            for w in (
                self.status_dot, self.state_label, self.say_label, self.model_label,
                self.instruction_label, self.chip_label, self.notice_label,
            ):
                w.set_can_target(False)

            # --- interactive panel ---
            self.panel_root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            self.panel_root.add_css_class("hex-card")
            self.panel_root.add_css_class("hex-panel")
            panel_status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.panel_state_label = Gtk.Label(label="IDLE")
            self.panel_state_label.add_css_class("hex-title")
            self.voice_label = Gtk.Label(label="🎙 voz: modo texto")
            self.voice_label.add_css_class("hex-muted")
            self.panel_msg_label = Gtk.Label(label="")
            self.panel_msg_label.add_css_class("hex-muted")
            self.panel_msg_label.set_hexpand(True)
            self.panel_msg_label.set_xalign(1.0)
            panel_status_row.append(self.panel_state_label)
            panel_status_row.append(self.voice_label)
            panel_status_row.append(self.panel_msg_label)
            self.panel_root.append(panel_status_row)
            self.entry = Gtk.Entry()
            self.entry.add_css_class("hex-entry")
            self.entry.set_placeholder_text("Escribí una instrucción… (Enter envía)")
            self.entry.set_hexpand(True)
            self.entry.set_width_chars(36)
            self.entry.connect("activate", self._on_entry)
            self.panel_root.append(self.entry)
            self.panel_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.mode_button = Gtk.Button(label="Modo: texto")
            self.mode_button.add_css_class("hex-button")
            self.mode_button.add_css_class("hex-chip-button")
            self.mode_button.connect("clicked", self._on_mode)
            self.stop_button = Gtk.Button(label="Stop")
            self.stop_button.add_css_class("hex-button")
            self.stop_button.add_css_class("hex-stop")
            self.stop_button.connect("clicked", self._on_stop)
            panel_spacer = Gtk.Box()
            panel_spacer.set_hexpand(True)
            self.panel_box.append(self.mode_button)
            self.panel_box.append(panel_spacer)
            self.panel_box.append(self.stop_button)
            self.panel_root.append(self.panel_box)
            holder_panel = self.panel_root
            if not use_layer_shell:
                banner2 = Gtk.Label(label="GTK-X11 — sin layer-shell")
                banner2.add_css_class("hex-banner")
                wrap2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                wrap2.append(banner2)
                wrap2.append(self.panel_root)
                holder_panel = wrap2
            self.panel.set_child(holder_panel)
            self.panel.set_default_size(480, 150)
            self.hud.set_default_size(380, 84)
            # Escape must NOT trigger stop/double-Esc here: leave it unbound.
            esc = Gtk.EventControllerKey()
            esc.connect("key-pressed", self._on_panel_key)

            # --- confirmation modal ---
            modal_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            modal_box.add_css_class("hex-card")
            modal_box.add_css_class("hex-modal")
            modal_title = Gtk.Label(label="Confirmación requerida")
            modal_title.add_css_class("hex-title")
            modal_title.set_xalign(0.0)
            self.modal_question = Gtk.Label(label="")
            self.modal_question.add_css_class("hex-subtitle")
            self.modal_question.set_wrap(True)
            self.modal_question.set_max_width_chars(56)
            self.modal_question.set_xalign(0.0)
            self.modal_reason = Gtk.Label(label="")
            self.modal_reason.add_css_class("hex-muted")
            self.modal_reason.set_wrap(True)
            self.modal_reason.set_max_width_chars(56)
            self.modal_reason.set_xalign(0.0)
            self.modal_proposed = Gtk.Label(label="")
            self.modal_proposed.add_css_class("hex-proposed")
            self.modal_proposed.set_wrap(True)
            self.modal_proposed.set_max_width_chars(56)
            self.modal_proposed.set_xalign(0.0)
            self.modal_proposed.set_selectable(True)
            self.modal_countdown = Gtk.Label(label="30 s")
            self.modal_countdown.add_css_class("hex-countdown")
            self.modal_countdown.set_xalign(0.0)
            modal_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            modal_buttons.set_halign(Gtk.Align.END)
            self.deny_button = Gtk.Button(label="Denegar")
            self.deny_button.add_css_class("hex-button")
            self.deny_button.add_css_class("hex-deny")
            self.deny_button.connect("clicked", lambda _b: self._resolve_confirm("deny"))
            self.approve_button = Gtk.Button(label="Aprobar")
            self.approve_button.add_css_class("hex-button")
            self.approve_button.add_css_class("hex-approve")
            self.approve_button.connect("clicked", lambda _b: self._resolve_confirm("approve"))
            modal_buttons.append(self.deny_button)
            modal_buttons.append(self.approve_button)
            modal_box.append(modal_title)
            modal_box.append(self.modal_question)
            modal_box.append(self.modal_reason)
            modal_box.append(self.modal_proposed)
            modal_box.append(self.modal_countdown)
            modal_box.append(modal_buttons)
            holder_modal = modal_box
            if not use_layer_shell:
                b3 = Gtk.Label(label="GTK-X11 — sin layer-shell")
                b3.add_css_class("hex-banner")
                w3 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                w3.append(b3)
                w3.append(modal_box)
                holder_modal = w3
            self.modal.set_child(holder_modal)
            self.modal.set_default_size(540, 300)
            self.modal.set_visible(False)
            modal_keys = Gtk.EventControllerKey()
            modal_keys.connect("key-pressed", self._on_modal_key)
            self.modal.add_controller(modal_keys)

            # --- annotation canvas ---
            self.canvas = Gtk.DrawingArea()
            self.canvas.set_hexpand(True)
            self.canvas.set_vexpand(True)
            self.canvas.set_draw_func(self._draw_annotations)
            self.canvas.set_can_target(False)
            self.annotation_window.set_child(self.canvas)
            self.annotation_window.add_css_class("qviendo-annotations")
            self.annotation_window.set_visible(False)
            self._update_status_dot()
            self.panel.add_controller(esc)

            if use_layer_shell:
                self._configure_layer_window(
                    self.hud,
                    namespace="qviendo-hud",
                    anchors={"top": True, "right": True},
                    margins={"top": 12, "right": 12},
                    keyboard_mode=layer.KeyboardMode.NONE,
                )
                self._configure_layer_window(
                    self.panel,
                    namespace="qviendo-panel",
                    anchors={"bottom": True, "left": True},
                    margins={"bottom": 18, "left": 18},
                    keyboard_mode=layer.KeyboardMode.ON_DEMAND,
                )
                self._configure_layer_window(
                    self.modal,
                    namespace="qviendo-confirm",
                    anchors={},
                    margins={},
                    keyboard_mode=layer.KeyboardMode.EXCLUSIVE,
                )
                self._configure_layer_window(
                    self.annotation_window,
                    namespace="qviendo-annotations",
                    anchors={"top": True, "bottom": True, "left": True, "right": True},
                    margins={},
                    keyboard_mode=layer.KeyboardMode.NONE,
                    exclusive_zone=-1,
                )
            else:
                self.hud.set_default_size(380, 84)
                self.panel.set_default_size(480, 150)
                self.modal.set_default_size(540, 300)
                if self.annotations_available:
                    try:
                        self.annotation_window.fullscreen()
                    except Exception:
                        pass

            self.hud.set_visible(True)
            self.panel.set_visible(True)
            self.hud.present()
            self.panel.present()
            if use_layer_shell:
                # HUD + fullscreen annotation canvas click-through (empty input region).
                self._schedule_input_regions()
                GLib.timeout_add(150, self._schedule_input_regions)
                GLib.timeout_add(400, self._schedule_input_regions)
            else:
                self._schedule_input_regions()
            # Annotate expiry ticker + daemon state polling (no aggressive polling).
            GLib.timeout_add(66, self._annotation_tick)
            GLib.timeout_add(350, self._poll_daemon_status)

        def _configure_layer_window(
            self,
            window,
            namespace: str,
            anchors: dict[str, bool],
            margins: dict[str, int],
            keyboard_mode,
            exclusive_zone: int = 0,
        ) -> None:
            layer.init_for_window(window)
            layer.set_namespace(window, namespace)
            layer.set_layer(window, layer.Layer.OVERLAY)
            layer.set_keyboard_mode(window, keyboard_mode)
            layer.set_exclusive_zone(window, exclusive_zone)
            edge = layer.Edge
            mapping = {
                "top": edge.TOP,
                "bottom": edge.BOTTOM,
                "left": edge.LEFT,
                "right": edge.RIGHT,
            }
            for name, on in anchors.items():
                layer.set_anchor(window, mapping[name], bool(on))
            for name, px in margins.items():
                layer.set_margin(window, mapping[name], int(px))

        def _on_window_map(self, *_args) -> None:
            self._schedule_input_regions()

        def _schedule_input_regions(self, delay: int = 0) -> None:
            if self._input_retry_scheduled:
                return
            self._input_retry_scheduled = True
            if delay and delay > 0:
                GLib.timeout_add(int(delay), self._apply_click_through)
            else:
                GLib.idle_add(self._apply_click_through)

        def _apply_click_through(self) -> bool:
            self._input_retry_scheduled = False
            flags = self._input_regions
            targets = []
            if self.hud.get_visible():
                targets.append((self.hud, True, "hud_empty", flags))
            if self.annotation_window.get_visible():
                targets.append((self.annotation_window, True, "annotations_empty", flags))
            if self.panel.get_visible():
                targets.append((self.panel, False, "panel_normal", flags))
            if self.modal.get_visible():
                targets.append((self.modal, False, "modal_normal", flags))
            pending = apply_input_regions(targets)
            for window, empty, key, _f in pending:
                if empty and not self._click_through_warned:
                    self._click_through_warned = True
                    logger.warning(
                        "No se pudo aplicar input region vacía a %s; reintentando.", key
                    )
            if pending:
                self._schedule_input_regions(50)
            return False

        def _on_modal_key(self, _controller, keyval, _keycode, _state) -> bool:
            if self._active_confirm is None:
                return False
            try:
                if keyval in (Gdk.KEY_Escape, Gdk.KEY_n, Gdk.KEY_N):
                    self._resolve_confirm("deny")
                    return True
                if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_y, Gdk.KEY_Y):
                    self._resolve_confirm("approve")
                    return True
            except Exception:
                pass
            return False

        def _on_panel_key(self, _controller, keyval, _keycode, _state) -> bool:
            # Never consume Escape: global double-Esc lives in the evdev monitor.
            try:
                if keyval == Gdk.KEY_Escape:
                    return False
            except Exception:
                pass
            return False

        # --- panel actions ---
        def _on_entry(self, entry) -> None:
            text = entry.get_text().strip()
            if not text:
                return
            entry.set_text("")
            self.instruction_text = text[:160]
            self.instruction_label.set_text(f"instrucción: {self.instruction_text}")
            self.panel_msg_label.set_text("enviando…")

            def call():
                from .control import ControlUnavailable, request_daemon

                try:
                    reply = request_daemon("do", instruction=text, timeout=1.5)
                    msg = "aceptado" if reply.get("ok") else f"error: {reply.get('error', 'rechazado')}"
                except ControlUnavailable as exc:
                    msg = f"daemon no activo: {str(exc)[:80]}"
                GLib.idle_add(self._set_panel_msg, msg)

            threading.Thread(target=call, name="qviendo-panel-do", daemon=True).start()

        def _set_panel_msg(self, msg: str) -> bool:
            self.panel_msg_label.set_text(msg)
            self._update_voice_label()
            return False

        def _apply_mode(self, mode: str) -> bool:
            self.mode = mode if mode in ("text", "voice") else "text"
            shown = self._mode_display.get(self.mode, self.mode)
            self.mode_button.set_label(f"Modo: {shown}")
            self._update_voice_label()
            return False

        def _on_mode(self, _button) -> None:
            def call():
                from .control import ControlUnavailable, request_daemon

                try:
                    reply = request_daemon("hotkey", arg="mode", timeout=1.0)
                    mode = reply.get("mode") if isinstance(reply, dict) else None
                    if mode not in ("text", "voice"):
                        mode = "voice" if self.mode == "text" else "text"
                    GLib.idle_add(self._apply_mode, mode)
                except ControlUnavailable:
                    GLib.idle_add(
                        self._apply_mode,
                        "voice" if self.mode == "text" else "text",
                    )

            threading.Thread(target=call, name="qviendo-panel-mode", daemon=True).start()

        def _update_status_dot(self) -> None:
            dot = getattr(self, "status_dot", None)
            if dot is None:
                return
            for cls in ("hex-dot-active", "hex-dot-idle", "hex-dot-paused", "hex-dot-error"):
                try:
                    dot.remove_css_class(cls)
                except Exception:
                    pass
            active_states = {
                "LISTENING", "TRANSCRIBING", "THINKING", "EXECUTING",
                "OBSERVING", "STARTING", "WAITING_CONFIRM",
            }
            if self._listening or self._transcribing or self.state in active_states:
                cls = "hex-dot-active"
            elif self.state in ("PAUSED_HUMAN", "PAUSED"):
                cls = "hex-dot-paused"
            elif self.state in ("ABORTED",) or bool(getattr(self, "last_error", None)):
                cls = "hex-dot-error"
            else:
                cls = "hex-dot-idle"
            try:
                dot.add_css_class(cls)
            except Exception:
                pass

        def _update_voice_label(self) -> None:
            shown = self._mode_display.get(self.mode, self.mode)
            if self.state in ("PAUSED_HUMAN", "PAUSED"):
                vstate = "pausado (input humano) · Ctrl+Space nueva orden"
            elif self._transcribing:
                vstate = "transcribiendo…"
            elif self._listening:
                vstate = "escuchando…"
            elif self.mode == "voice":
                vstate = "lista (Ctrl+Space)"
            else:
                vstate = "modo texto (Ctrl+Alt+d)"
            self.voice_label.set_text(f"🎙 voz: {vstate}")
            self.chip_label.set_text(f"modo: {shown} · voz: {vstate}")

        def _on_stop(self, _button) -> None:
            self.panel_msg_label.set_text("STOP…")

            def call():
                from .control import ControlUnavailable, request_daemon

                try:
                    request_daemon("stop", timeout=0.5)
                    msg = "STOP enviado"
                except ControlUnavailable:
                    msg = "STOP (daemon no activo)"
                GLib.idle_add(self._set_panel_msg, msg)

            threading.Thread(target=call, name="qviendo-panel-stop", daemon=True).start()

        # --- state updates from daemon/session socket ---
        def update_state(self, payload: dict) -> None:
            def apply() -> bool:
                if "run_mode" in payload and payload.get("run_mode"):
                    self.run_mode = str(payload.get("run_mode"))
                if "capture_mode" in payload and payload.get("capture_mode"):
                    self.capture_mode = str(payload.get("capture_mode"))
                if "state" in payload and payload.get("state"):
                    self.state = str(payload["state"])
                    self.status_text = self.state
                    self.state_label.set_text(
                        f"qviendo · {self.state} · {self.run_mode}"
                    )
                    self.panel_state_label.set_text(
                        f"estado: {self.state} · {self.run_mode}"
                    )
                    self._listening = self.state == "LISTENING"
                    if self.state in ("PAUSED_HUMAN", "PAUSED"):
                        hint = (
                            "Pausado por input humano · Ctrl+Space inicia nueva orden · "
                            "`qviendo resume` reanuda"
                        )
                        self.notice_text = hint
                        self.notice_label.set_text("aviso: " + hint)
                        self.panel_msg_label.set_text(hint)
                        self.notice_label.add_css_class("hex-notice-paused")
                        self._paused_hint_active = True
                    elif self._paused_hint_active:
                        self.notice_text = ""
                        self.notice_label.set_text("")
                        self.panel_msg_label.set_text("")
                        self.notice_label.remove_css_class("hex-notice-paused")
                        self._paused_hint_active = False
                    self._update_voice_label()
                if "say" in payload:
                    self.say_text = str(payload.get("say") or "")
                    self.say_label.set_text(self.say_text[:300])
                if "mode" in payload and payload.get("mode") in ("text", "voice"):
                    self.mode = str(payload.get("mode"))
                    shown = self._mode_display.get(self.mode, self.mode)
                    self.mode_button.set_label(f"Modo: {shown}")
                if "listening" in payload:
                    self._listening = bool(payload.get("listening"))
                if "transcribing" in payload:
                    self._transcribing = bool(payload.get("transcribing"))
                if "transcript" in payload:
                    self.transcript_text = str(payload.get("transcript") or "")[:2000]
                    if self.transcript_text:
                        self.say_label.set_text(f"🎙 {self.transcript_text[:250]}")
                if "active_model" in payload:
                    self.model_text = str(payload.get("active_model") or "")
                    self.model_label.set_text(f"modelo: {self.model_text or '—'}")
                if "instruction" in payload:
                    self.instruction_text = str(payload.get("instruction") or "")[:160]
                    self.instruction_label.set_text(
                        f"instrucción: {self.instruction_text}" if self.instruction_text else ""
                    )
                self._update_voice_label()
                self._update_status_dot()
                return False

            GLib.idle_add(apply)
            return True

        def notify(self, kind: str) -> bool:
            def apply() -> bool:
                self.notice_text = str(kind)[:80]
                self.notice_label.set_text(f"aviso: {self.notice_text}" if self.notice_text else "")
                self.panel_msg_label.set_text(self.notice_text)
                return False

            GLib.idle_add(apply)
            return True

        def _poll_daemon_status(self) -> bool:
            from .config import control_socket_path

            if not self.hidden and control_socket_path().exists():
                try:
                    from .control import ControlUnavailable, request_daemon

                    snap = request_daemon("status", timeout=0.15)
                    if snap.get("ok"):
                        fields = {
                            "state": snap.get("state") or "IDLE",
                            "active_model": snap.get("active_model"),
                            "mode": snap.get("mode"),
                            "listening": snap.get("listening"),
                            "transcribing": snap.get("transcribing"),
                            "transcript": snap.get("transcript"),
                        }
                        h = json.dumps(fields, sort_keys=True)
                        if h != self._last_status_hash:
                            self._last_status_hash = h
                            self.update_state(fields)
                except ControlUnavailable:
                    pass
                except Exception:
                    pass
            return True

        # --- annotations ---
        def add_annotation(self, payload: dict) -> bool:
            ann = payload.get("annotation") if isinstance(payload, dict) else None
            if not isinstance(ann, dict):
                return False
            fw = payload.get("frame_width")
            fh = payload.get("frame_height")
            self.annotations.add(ann, frame_width=fw, frame_height=fh)

            def show() -> bool:
                if not self.annotations_available:
                    if not self._annotations_warned:
                        self._annotations_warned = True
                        logger.warning(
                            "annotations_available=false: anotación guardada pero no dibujada "
                            "(sin compositor en gtk-x11)."
                        )
                    return False
                if not self.hidden:
                    self.annotation_window.set_visible(True)
                    self.annotation_window.present()
                    self._input_regions["annotations_empty"] = False
                    self._schedule_input_regions()
                    self.canvas.queue_draw()
                return False

            GLib.idle_add(show)
            return True

        def clear_annotations(self) -> bool:
            self.annotations.clear()

            def hide() -> bool:
                self.annotation_window.set_visible(False)
                self.canvas.queue_draw()
                return False

            GLib.idle_add(hide)
            return True

        def _annotation_tick(self) -> bool:
            changed = self.annotations.prune()
            if not self.annotations_available:
                return True
            if changed or self.annotations.count() > 0:
                if not self.hidden and self.annotations.count() > 0:
                    if not self.annotation_window.get_visible():
                        self.annotation_window.set_visible(True)
                        self.annotation_window.present()
                        self._input_regions["annotations_empty"] = False
                        self._schedule_input_regions()
                elif self.annotations.count() == 0 and self.annotation_window.get_visible():
                    self.annotation_window.set_visible(False)
                self.canvas.queue_draw()
            elif self.annotations.count() == 0 and self.annotation_window.get_visible():
                self.annotation_window.set_visible(False)
            return True

        @staticmethod
        def _hex_rgba(hex_color: str, alpha: float = 1.0):
            h = hex_color.lstrip("#")
            return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0, alpha)

        def _draw_label_box(self, cr, label: str, x: float, y: float) -> None:
            if not label:
                return
            cr.set_font_size(13.0)
            ext = cr.text_extents(label)
            pad_x, pad_y = 8.0, 5.0
            bx = x - pad_x
            by = y + ext.y_bearing - pad_y
            bw = ext.x_advance + pad_x * 2
            bh = ext.height + pad_y * 2
            cr.set_source_rgba(*self._hex_rgba(HEX_PALETTE["bg"], 0.96))
            cr.rectangle(bx, by, bw, bh)
            cr.fill()
            cr.set_source_rgba(*self._hex_rgba(HEX_PALETTE["border"], 1.0))
            cr.set_line_width(1.0)
            cr.rectangle(bx, by, bw, bh)
            cr.stroke()
            cr.set_source_rgba(*self._hex_rgba(HEX_PALETTE["text"], 1.0))
            cr.move_to(x, y)
            cr.show_text(label)

        def _draw_annotations(self, area, cr, width, height) -> None:
            items = self.annotations.active()
            if not items:
                return
            accent = self._hex_rgba(HEX_PALETTE["accent"], 0.98)
            for it in items:
                sx = 1.0
                sy = 1.0
                if it.get("frame_w"):
                    sx = max(1.0, float(width)) / float(it["frame_w"])
                if it.get("frame_h"):
                    sy = max(1.0, float(height)) / float(it["frame_h"])
                x = it["x"] * sx
                y = it["y"] * sy
                cr.save()
                cr.set_source_rgba(*accent)
                cr.set_line_width(3.5)
                shape = it.get("shape")
                if shape == "circle":
                    r = max(4.0, it.get("r", 24) * sx)
                    cr.arc(x, y, r, 0, 2 * 3.141592653589793)
                    cr.stroke()
                elif shape == "arrow":
                    to = it.get("to") or [x + 80, y]
                    tx = float(to[0]) * sx if len(to) >= 2 else x + 80
                    ty = float(to[1]) * sy if len(to) >= 2 else y
                    cr.move_to(x, y)
                    cr.line_to(tx, ty)
                    cr.stroke()
                    cr.arc(tx, ty, 6.0, 0, 2 * 3.141592653589793)
                    cr.fill()
                elif shape == "text":
                    lab = it.get("label") or "texto"
                    self._draw_label_box(cr, lab, x, y + 14)
                label = it.get("label") or ""
                if label and shape != "text":
                    self._draw_label_box(cr, label, x + 12, max(24, y - 18))
                cr.restore()

        # --- confirmation modal (blocking from caller's point of view) ---
        def request_confirm(
            self,
            confirm_id: str,
            question: str,
            reason: str,
            proposed: dict,
            timeout_s: float = 30.0,
            cancel_event=None,
        ) -> str:
            with self._confirm_lock:
                if self._active_confirm is not None:
                    return "deny"
                state: dict = {
                    "id": confirm_id,
                    "event": threading.Event(),
                    "decision": None,
                    "lock": threading.Lock(),
                    "deadline": time.monotonic() + max(0.05, float(timeout_s)),
                    "timeout_s": max(0.05, float(timeout_s)),
                    "cancel_event": cancel_event,
                }
                self._active_confirm = state

            def show() -> bool:
                self.modal_question.set_text(question or "¿Confirmás esta acción?")
                self.modal_reason.set_text(reason or "")
                self.modal_proposed.set_text("Acción propuesta: " + _format_proposed(proposed))
                remaining = max(0.0, state["deadline"] - time.monotonic())
                self.modal_countdown.set_text(f"{int(remaining + 0.999)} s (timeout = denegar)")
                if not self.hidden:
                    self.modal.set_visible(True)
                    self.modal.present()
                    self._schedule_input_regions()
                return False

            GLib.idle_add(show)

            def tick() -> bool:
                with state["lock"]:
                    if state["decision"] is not None:
                        return False
                now = time.monotonic()
                if cancel_event is not None and cancel_event.is_set():
                    self._finalize_confirm(state, "deny")
                    return False
                remaining = state["deadline"] - now
                if remaining <= 0:
                    self._finalize_confirm(state, "timeout")
                    return False
                try:
                    self.modal_countdown.set_text(f"{int(remaining + 0.999)} s (timeout = denegar)")
                except Exception:
                    pass
                return True

            GLib.timeout_add(80, tick)

            # Waiter in <=50 ms slices (respects cancel_event and timeout).
            while not state["event"].is_set():
                if cancel_event is not None and cancel_event.is_set():
                    self._finalize_confirm(state, "deny")
                    break
                if time.monotonic() >= state["deadline"]:
                    self._finalize_confirm(state, "timeout")
                    break
                state["event"].wait(0.05)
            return str(state["decision"] or "deny")

        def _hide_modal_for(self, state: dict) -> None:
            if self._active_confirm is state:
                self.modal.set_visible(False)
                self._active_confirm = None

        def _finalize_confirm(self, state: dict, decision: str) -> None:
            with state["lock"]:
                if state["decision"] is not None:
                    return
                state["decision"] = decision
            if threading.current_thread() is self._main_thread:
                # Hide synchronously before signalling the waiter.
                self._hide_modal_for(state)
                state["event"].set()
            else:
                def _finish() -> bool:
                    self._hide_modal_for(state)
                    state["event"].set()
                    return False

                GLib.idle_add(_finish)

        def _resolve_confirm(self, decision: str) -> None:
            state = self._active_confirm
            if state is None:
                return
            self._finalize_confirm(state, decision)

        def show_panel(self) -> bool:
            hold = threading.Event()
            hold.ok = False  # type: ignore[attr-defined]

            def finish() -> bool:
                hold.ok = True  # type: ignore[attr-defined]
                hold.set()
                return False

            def do_show_panel() -> bool:
                try:
                    self.hidden = False
                    self.hud.set_visible(True)
                    self.panel.set_visible(True)
                    self.panel.present()
                    self.panel_open = True
                    try:
                        self.entry.grab_focus()
                    except Exception:
                        pass
                    self._schedule_input_regions()
                    display = Gdk.Display.get_default()
                    if display is not None and hasattr(display, "sync"):
                        try:
                            display.sync()
                        except Exception:
                            pass
                    GLib.timeout_add(25, finish)
                except Exception:
                    hold.set()
                return False

            GLib.idle_add(do_show_panel)
            hold.wait(timeout=0.5)
            return bool(getattr(hold, "ok", False))

        def hide_panel(self) -> bool:
            hold = threading.Event()
            hold.ok = False  # type: ignore[attr-defined]

            def finish() -> bool:
                hold.ok = True  # type: ignore[attr-defined]
                hold.set()
                return False

            def do_hide_panel() -> bool:
                try:
                    self.panel.set_visible(False)
                    self.panel_open = False
                    self._schedule_input_regions()
                    display = Gdk.Display.get_default()
                    if display is not None and hasattr(display, "sync"):
                        try:
                            display.sync()
                        except Exception:
                            pass
                    GLib.timeout_add(25, finish)
                except Exception:
                    hold.set()
                return False

            GLib.idle_add(do_hide_panel)
            hold.wait(timeout=0.5)
            return bool(getattr(hold, "ok", False))

        def hide_ui(self) -> bool:
            """Hide HUD/panel/modal but leave annotations until TTL expiry."""
            hold = threading.Event()
            hold.ok = False  # type: ignore[attr-defined]

            def finish() -> bool:
                hold.ok = True  # type: ignore[attr-defined]
                hold.set()
                return False

            def do_hide_ui() -> bool:
                try:
                    self.hud.set_visible(False)
                    self.panel.set_visible(False)
                    self.modal.set_visible(False)
                    self.panel_open = False
                    if self.annotations_available and self.annotations.count() > 0:
                        self.annotation_window.set_visible(True)
                        self.annotation_window.present()
                    self._schedule_input_regions()
                    display = Gdk.Display.get_default()
                    if display is not None and hasattr(display, "sync"):
                        try:
                            display.sync()
                        except Exception:
                            pass
                    GLib.timeout_add(30, finish)
                except Exception:
                    hold.set()
                return False

            GLib.idle_add(do_hide_ui)
            hold.wait(timeout=0.5)
            return bool(getattr(hold, "ok", False))

        # --- hide/show handshake ---
        def _all_windows(self):
            return (self.hud, self.panel, self.modal, self.annotation_window)

        def hide(self, seq: int) -> bool:
            ev = threading.Event()
            ev.ok = False  # type: ignore[attr-defined]
            self._events[seq] = ev

            def finish() -> bool:
                ev.ok = True  # type: ignore[attr-defined]
                ev.set()
                return False

            def do_hide() -> bool:
                try:
                    self.hidden = True
                    self.panel_open = False
                    for w in self._all_windows():
                        w.set_visible(False)
                    display = Gdk.Display.get_default()
                    if display is not None and hasattr(display, "sync"):
                        try:
                            display.sync()
                        except Exception:
                            pass
                    # Give the compositor one frame to unmap surfaces before ACK.
                    GLib.timeout_add(50, finish)
                except Exception:
                    ev.set()
                return False

            GLib.idle_add(do_hide)
            ev.wait(timeout=1.2)
            self._events.pop(seq, None)
            return bool(getattr(ev, "ok", False))

        def show(self) -> bool:
            hold = threading.Event()
            hold.ok = False  # type: ignore[attr-defined]

            def finish() -> bool:
                hold.ok = True  # type: ignore[attr-defined]
                hold.set()
                return False

            def do_show() -> bool:
                try:
                    self.hidden = False
                    self.hud.set_visible(True)
                    self.panel.set_visible(True)
                    self.panel_open = True
                    self.hud.present()
                    self.panel.present()
                    if self._active_confirm is not None:
                        self.modal.set_visible(True)
                        self.modal.present()
                    if self.annotations_available and self.annotations.count() > 0:
                        self.annotation_window.set_visible(True)
                        self.annotation_window.present()
                    self._schedule_input_regions()
                    display = Gdk.Display.get_default()
                    if display is not None and hasattr(display, "sync"):
                        try:
                            display.sync()
                        except Exception:
                            pass
                    GLib.timeout_add(25, finish)
                except Exception:
                    hold.set()
                return False

            GLib.idle_add(do_show)
            hold.wait(timeout=1.0)
            return bool(getattr(hold, "ok", False))

        def status(self) -> dict:
            return {
                "status": self.status_text,
                "state": self.state,
                "mode": self.mode,
                "run_mode": self.run_mode,
                "capture_mode": self.capture_mode,
                "hidden": self.hidden,
                "backend": backend_label,
                "layer_shell": use_layer_shell,
                "annotations_available": bool(self.annotations_available),
                "annotations": self.annotations.count(),
                "confirm_active": self._active_confirm is not None,
                "listening": self._listening,
                "transcribing": self._transcribing,
                "panel_open": bool(self.panel_open),
                "input_regions": dict(self._input_regions),
            }

    app = Gtk.Application(
        application_id="ar.qviendo.overlay.v1b",
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )
    holder: dict = {}

    def on_activate(_app) -> None:
        ui = OverlayUI(app)
        holder["ui"] = ui
        server = OverlayCommandServer(
            sock_path,
            on_hide=ui.hide,
            on_show=ui.show,
            on_status=ui.status,
            on_confirm=ui.request_confirm,
            on_notify=ui.notify,
            on_state=ui.update_state,
            on_annotate=ui.add_annotation,
            on_clear=ui.clear_annotations,
            on_hide_ui=ui.hide_ui,
            on_show_panel=ui.show_panel,
            on_hide_panel=ui.hide_panel,
        )
        server.prepare()
        server.start()
        holder["server"] = server

        def on_shutdown(_app) -> None:
            srv = holder.get("server")
            if srv is not None:
                srv.stop()

        app.connect("shutdown", on_shutdown)

    app.connect("activate", on_activate)
    try:
        import signal

        GLib.unix_signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (app.quit(), True)[1]
        )
        GLib.unix_signal_add(
            GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (app.quit(), True)[1]
        )
    except Exception:
        pass
    return int(app.run(None))


__all__ = [
    "AnnotationStore",
    "HEX_CSS",
    "HEX_PALETTE",
    "LAYER_SHELL_INSTRUCTION",
    "OverlayClient",
    "OverlayCommandServer",
    "OverlayHandshakeError",
    "OverlayProtocolError",
    "OverlayUnavailable",
    "annotations_available_for",
    "check_overlay",
    "apply_theme",
    "detect_window_backend",
    "reset_theme_cache",
    "select_overlay_backend",
    "run_overlay",
]

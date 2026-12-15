"""GTK4 + gtk4-layer-shell overlay skeleton (v0).

The overlay is split into two surfaces:
  * HUD: informational (state + chip), click-through (empty Wayland input region).
  * Interactive panel: Stop button + text entry; only this surface receives input.

Handshake with capture.py over ``$XDG_RUNTIME_DIR/qviendo/overlay.sock``:
  client -> ``hide <seq>``  server -> ``ACK <seq>`` (after window is unmapped/synced)
  client -> ``show``        server -> ``OK``

Gtk4LayerShell is imported lazily. If the typelib is missing, ``--check`` reports
what is missing and normal mode fails with an explicit instruction. ``--dev`` runs
a clearly-labelled plain GTK4 window fallback for development ONLY (it is NOT
layer-shell and does not claim to be click-through).
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import socket
import threading
from pathlib import Path
from typing import Callable

from .config import ensure_runtime_dir, overlay_socket_path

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


def check_overlay() -> dict:
    """Check GTK4 and Gtk4LayerShell availability without importing them at module load."""
    result: dict = {
        "gtk4": {"available": False, "error": None},
        "gtk4_layer_shell": {"available": False, "error": None},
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
        result["missing"].append("Gtk4LayerShell typelib (gui-libs/gtk4-layer-shell)")
    result["ready"] = result["gtk4"]["available"] and result["gtk4_layer_shell"]["available"]
    return result


class OverlayClient:
    """Client side of the capture <-> overlay handshake (no GTK dependency)."""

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


class OverlayCommandServer(threading.Thread):
    """Small AF_UNIX line server used by the GTK overlay (pure Python, testable)."""

    def __init__(
        self,
        socket_path: Path | str,
        on_hide: Callable[[int], bool],
        on_show: Callable[[], bool],
        on_status: Callable[[], dict] | None = None,
    ) -> None:
        super().__init__(name="qviendo-overlay-socket", daemon=True)
        self.socket_path = Path(socket_path)
        self.on_hide = on_hide
        self.on_show = on_show
        self.on_status = on_status
        self._stop = threading.Event()
        self._sock: socket.socket | None = None

    def prepare(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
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
        sock.listen(8)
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
            with conn:
                try:
                    conn.settimeout(3.0)
                    data = b""
                    while b"\n" not in data and len(data) < 4096:
                        part = conn.recv(1024)
                        if not part:
                            break
                        data += part
                    line = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
                    reply = self._handle(line)
                    conn.sendall((reply + "\n").encode())
                except Exception as exc:  # never kill the UI loop for a bad client
                    try:
                        conn.sendall(f"ERR {exc}\n".encode())
                    except OSError:
                        pass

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
        return f"ERR unknown command {cmd}"


# --- GTK4 / layer-shell implementation (all imports lazy) -------------------

def _gpointer(obj) -> int | None:
    """Extract the native pointer from a PyGObject wrapper via its PyCapsule."""
    try:
        cap = obj.__gpointer__
        pyapi = ctypes.pythonapi
        get_name = pyapi.PyCapsule_GetName
        get_name.argtypes = [ctypes.py_object]
        get_name.restype = ctypes.c_char_p
        get_ptr = pyapi.PyCapsule_GetPointer
        get_ptr.argtypes = [ctypes.py_object, ctypes.c_char_p]
        get_ptr.restype = ctypes.c_void_p
        name = get_name(cap)
        return int(get_ptr(cap, name) or 0)
    except Exception:
        return None


def _set_empty_input_region(window) -> bool:
    """Best-effort Wayland empty input region (pointer click-through for the HUD).

    gtk4-layer-shell has no Python API for input regions, so use the
    GdkWaylandSurface -> wl_surface pointer and libwayland-client directly.
    Returns False if anything is unavailable (never fakes success).
    """
    try:
        surface = window.get_surface()
        if surface is None:
            return False
        surf_ptr = _gpointer(surface)
        if not surf_ptr:
            return False
        gtk = ctypes.CDLL("libgtk-4.so.1")
        get_wl = gtk.gdk_wayland_surface_get_wl_surface
        get_wl.argtypes = [ctypes.c_void_p]
        get_wl.restype = ctypes.c_void_p
        wl_surface = get_wl(ctypes.c_void_p(surf_ptr))
        if not wl_surface:
            return False
        wl = ctypes.CDLL("libwayland-client.so.0")
        wl_region_create = wl.wl_region_create
        wl_region_create.argtypes = [ctypes.c_void_p]
        wl_region_create.restype = ctypes.c_void_p
        wl_surface_set_input_region = wl.wl_surface_set_input_region
        wl_surface_set_input_region.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        wl_region_destroy = wl.wl_region_destroy
        wl_region_destroy.argtypes = [ctypes.c_void_p]
        region = wl_region_create(wl_surface)
        if not region:
            return False
        wl_surface_set_input_region(ctypes.c_void_p(wl_surface), ctypes.c_void_p(region))
        wl_region_destroy(ctypes.c_void_p(region))
        return True
    except Exception:
        return False


def _require_gtk(with_layer_shell: bool):
    try:
        import gi  # type: ignore

        gi.require_version("Gtk", "4.0")
        gi.require_version("Gdk", "4.0")
        from gi.repository import Gdk, GLib, Gtk  # type: ignore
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
    return Gtk, Gdk, GLib, layer


def run_overlay(dev: bool = False, socket_path: Path | str | None = None) -> int:
    """Run the overlay GTK main loop. ``dev=True`` is the non-layer-shell fallback."""
    Gtk, Gdk, GLib, layer = _require_gtk(with_layer_shell=not dev)
    sock_path = Path(socket_path) if socket_path else overlay_socket_path()
    if not dev:
        ensure_runtime_dir()

    class OverlayUI:
        def __init__(self, app) -> None:
            self.app = app
            self.status_text = "IDLE"
            self.mode = "text"  # canonical: text | voice
            self._click_through_warned = False
            self.hidden = False
            self._events: dict[int, threading.Event] = {}

            self.hud = Gtk.Window(application=app)
            self.panel = Gtk.Window(application=app)
            self.hud.set_title("qviendo HUD" + (" — DEV FALLBACK (NO layer-shell)" if dev else ""))
            self.panel.set_title("qviendo panel" + (" — DEV FALLBACK (NO layer-shell)" if dev else ""))

            self.hud_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            self.hud_box.set_margin_top(8)
            self.hud_box.set_margin_bottom(8)
            self.hud_box.set_margin_start(12)
            self.hud_box.set_margin_end(12)
            self.state_label = Gtk.Label(label="qviendo · IDLE")
            self.chip_label = Gtk.Label(label="modo: texto")
            self._mode_display = {"text": "texto", "voice": "voz"}
            self.chip_label.add_css_class("dim-label")
            self.hud_box.append(self.state_label)
            self.hud_box.append(self.chip_label)
            holder_hud = self.hud_box
            if dev:
                banner = Gtk.Label(label="DEV FALLBACK — NO layer-shell")
                banner.add_css_class("warning")
                wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                wrap.append(banner)
                wrap.append(self.hud_box)
                holder_hud = wrap
            self.hud.set_child(holder_hud)
            self.hud_box.set_can_target(False)
            for w in (self.state_label, self.chip_label):
                w.set_can_target(False)

            panel_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            panel_box.set_margin_top(8)
            panel_box.set_margin_bottom(8)
            panel_box.set_margin_start(10)
            panel_box.set_margin_end(10)
            self.entry = Gtk.Entry()
            self.entry.set_placeholder_text("Escribí una instrucción…")
            self.entry.set_hexpand(True)
            self.entry.set_width_chars(24)
            self.entry.connect("activate", self._on_entry)
            self.mode_button = Gtk.Button(label="Modo: texto")
            self.mode_button.connect("clicked", self._on_mode)
            self.stop_button = Gtk.Button(label="Stop")
            self.stop_button.add_css_class("destructive-action")
            self.stop_button.connect("clicked", self._on_stop)
            panel_box.append(self.entry)
            panel_box.append(self.mode_button)
            panel_box.append(self.stop_button)
            holder_panel = panel_box
            if dev:
                banner2 = Gtk.Label(label="DEV FALLBACK — NO layer-shell (solo desarrollo)")
                banner2.add_css_class("warning")
                wrap2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                wrap2.append(banner2)
                wrap2.append(panel_box)
                holder_panel = wrap2
            self.panel.set_child(holder_panel)
            self.panel.set_default_size(520, 76)
            self.hud.set_default_size(320, 60)

            if not dev:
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

            self.hud.set_visible(True)
            self.panel.set_visible(True)
            self.hud.present()
            self.panel.present()
            if not dev:
                # HUD click-through (empty input region), retry after first frame.
                GLib.timeout_add(20, self._hud_click_through)
                GLib.timeout_add(150, self._hud_click_through)

        def _configure_layer_window(
            self,
            window,
            namespace: str,
            anchors: dict[str, bool],
            margins: dict[str, int],
            keyboard_mode,
        ) -> None:
            layer.init_for_window(window)
            layer.set_namespace(window, namespace)
            layer.set_layer(window, layer.Layer.OVERLAY)
            layer.set_keyboard_mode(window, keyboard_mode)
            layer.set_exclusive_zone(window, 0)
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

        def _hud_click_through(self) -> bool:
            if self.hud.get_surface() is not None:
                ok = _set_empty_input_region(self.hud)
                if not ok and not self._click_through_warned:
                    self._click_through_warned = True
                    logger.warning(
                        "No se pudo aplicar input region vacía al HUD; el HUD podría "
                        "capturar clicks (revisar Gtk4LayerShell/libwayland)."
                    )
            return False

        def _on_entry(self, entry) -> None:
            text = entry.get_text().strip()
            if text:
                self.chip_label.set_text(f"entrada: {text[:60]}")
                entry.set_text("")

        def _on_mode(self, _button) -> None:
            self.mode = "voice" if self.mode == "text" else "text"
            shown = self._mode_display.get(self.mode, self.mode)
            self.mode_button.set_label(f"Modo: {shown}")
            self.chip_label.set_text(f"modo: {shown}")

        def _on_stop(self, _button) -> None:
            from .control import ControlUnavailable, request_daemon

            try:
                request_daemon("stop", timeout=0.5)
                self.set_status("STOPPED")
            except ControlUnavailable:
                self.set_status("STOP (daemon no activo)")
            self.chip_label.set_text("STOP pulsado")

        def set_status(self, text: str) -> None:
            self.status_text = text
            self.state_label.set_text(f"qviendo · {text}")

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
                    self.hud.set_visible(False)
                    self.panel.set_visible(False)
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
                    self.hud.present()
                    self.panel.present()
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
                "mode": self.mode,
                "hidden": self.hidden,
                "layer_shell": not dev,
            }

    app = Gtk.Application(application_id="ar.qviendo.overlay.v0")
    holder: dict = {}

    def on_activate(_app) -> None:
        ui = OverlayUI(app)
        holder["ui"] = ui
        server = OverlayCommandServer(
            sock_path,
            on_hide=ui.hide,
            on_show=ui.show,
            on_status=ui.status,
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
    "LAYER_SHELL_INSTRUCTION",
    "OverlayClient",
    "OverlayCommandServer",
    "OverlayHandshakeError",
    "OverlayProtocolError",
    "OverlayUnavailable",
    "check_overlay",
    "run_overlay",
]

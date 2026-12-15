"""`qviendo` CLI entrypoint (v0)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import overlay_socket_path
from .control import ControlUnavailable, request_daemon
from .doctor import run_doctor


def _print_json(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def cmd_doctor(_args) -> int:
    report = run_doctor()
    _print_json(report)
    return int(report["overall"].get("exit_code", 0))


def cmd_status(_args) -> int:
    try:
        reply = request_daemon("status")
        out = {"ok": True, "daemon": "running", "reply": reply}
        _print_json(out)
        return 0
    except ControlUnavailable as exc:
        _print_json(
            {
                "ok": False,
                "daemon": "stopped",
                "error": str(exc),
                "hint": "Iniciar con `qviendo daemon --ensure`.",
            }
        )
        return 0


def cmd_hotkey(args) -> int:
    try:
        reply = request_daemon("hotkey", arg=args.action)
        _print_json({"ok": True, "reply": reply})
        return 0
    except ControlUnavailable as exc:
        _print_json(
            {
                "ok": False,
                "error": str(exc),
                "hint": "El daemon no está activo; ejecutar `qviendo daemon --ensure`.",
            }
        )
        return 1


def cmd_stop(_args) -> int:
    try:
        reply = request_daemon("stop")
        _print_json({"ok": True, "reply": reply})
        return 0
    except ControlUnavailable as exc:
        _print_json({"ok": True, "already_stopped": True, "daemon": "stopped", "detail": str(exc)})
        return 0


def cmd_daemon(args) -> int:
    from .daemon import run_daemon

    return run_daemon(ensure=bool(args.ensure))


def cmd_overlay(args) -> int:
    from .overlay import OverlayUnavailable, check_overlay, run_overlay

    if args.check:
        info = check_overlay()
        info["socket"] = str(Path(args.socket) if args.socket else overlay_socket_path())
        info["dev_fallback_available"] = bool(info["gtk4"]["available"])
        _print_json(info)
        return 0 if info["ready"] else 1
    try:
        return run_overlay(dev=bool(args.dev), socket_path=args.socket)
    except OverlayUnavailable as exc:
        _print_json({"ok": False, "error": str(exc), "dev_fallback_hint": "probar `qviendo overlay --check` o `qviendo overlay --dev`"})
        return 2
    except Exception as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="qviendo", description="qviendo — escritorio operado por IA (v0)")
    p.add_argument("--version", action="version", version=f"qviendo {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("doctor", help="reporte JSON de chequeos del entorno")
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("status", help="estado del daemon vía socket")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("hotkey", help="stub de hotkey vía socket (toggle|mode)")
    sp.add_argument("action", choices=["toggle", "mode"])
    sp.set_defaults(func=cmd_hotkey)

    sp = sub.add_parser("stop", help="kill switch vía socket del daemon")
    sp.set_defaults(func=cmd_stop)

    sp = sub.add_parser("daemon", help="daemon stub v0")
    sp.add_argument("--ensure", action="store_true", help="no duplicar si ya está corriendo")
    sp.set_defaults(func=cmd_daemon)

    sp = sub.add_parser("overlay", help="overlay GTK4 + gtk4-layer-shell (v0 skeleton)")
    sp.add_argument("--check", action="store_true", help="reporta si GTK4/Gtk4LayerShell están disponibles")
    sp.add_argument("--dev", action="store_true", help="fallback GTK4 sin layer-shell SOLO para desarrollo")
    sp.add_argument("--socket", default=None, help="socket Unix alternativo para overlay.sock")
    sp.set_defaults(func=cmd_overlay)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

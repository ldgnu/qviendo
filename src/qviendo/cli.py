"""`qviendo` CLI entrypoint (v1a)."""
from __future__ import annotations

import argparse
import json
import sys
import time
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


def cmd_do(args) -> int:
    instruction = " ".join(args.instruction).strip()
    if not instruction:
        _print_json({"ok": False, "error": "instrucción vacía"})
        return 2
    try:
        reply = request_daemon("do", instruction=instruction, timeout=5.0)
    except ControlUnavailable as exc:
        _print_json(
            {
                "ok": False,
                "error": str(exc),
                "hint": "El daemon no está activo; ejecutar `qviendo daemon --ensure`.",
            }
        )
        return 1
    if not reply.get("ok"):
        _print_json({"ok": False, "reply": reply})
        return 1
    if not args.wait:
        _print_json({"ok": True, "accepted": True, "reply": reply})
        return 0
    deadline = time.monotonic() + float(args.wait_timeout)
    last = reply
    terminal = {"DONE", "ABORTED", "PAUSED", "IDLE"}
    while time.monotonic() < deadline:
        time.sleep(0.2)
        try:
            st = request_daemon("status", timeout=2.0)
        except ControlUnavailable:
            break
        last = st
        if st.get("state") in terminal:
            break
    _print_json({"ok": True, "reply": last})
    return 0


def cmd_confirm(args) -> int:
    try:
        reply = request_daemon("confirm", decision=args.decision, timeout=3.0)
    except ControlUnavailable as exc:
        _print_json(
            {
                "ok": False,
                "error": str(exc),
                "hint": "El daemon no está activo; ejecutar `qviendo daemon --ensure`.",
            }
        )
        return 1
    _print_json({"ok": bool(reply.get("ok")), "reply": reply})
    return 0 if reply.get("ok") else 1


def cmd_resume(_args) -> int:
    try:
        reply = request_daemon("resume", timeout=3.0)
    except ControlUnavailable as exc:
        _print_json(
            {
                "ok": False,
                "error": str(exc),
                "hint": "El daemon no está activo; ejecutar `qviendo daemon --ensure`.",
            }
        )
        return 1
    _print_json({"ok": bool(reply.get("ok")), "reply": reply})
    return 0 if reply.get("ok") else 1


def cmd_daemon(args) -> int:
    from .daemon import run_daemon

    return run_daemon(
        ensure=bool(args.ensure),
        allow_no_evdev=bool(getattr(args, "allow_no_evdev", False)),
    )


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
    p = argparse.ArgumentParser(prog="qviendo", description="qviendo — escritorio operado por IA (v1a)")
    p.add_argument("--version", action="version", version=f"qviendo {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("doctor", help="reporte JSON de chequeos del entorno")
    sp.set_defaults(func=cmd_doctor)

    sp = sub.add_parser("status", help="estado del daemon vía socket")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("do", help="iniciar sesión de texto en el daemon: qviendo do \"instrucción\"")
    sp.add_argument("instruction", nargs="+", help="instrucción de texto")
    sp.add_argument("--wait", action="store_true", help="esperar a que la sesión termine y reportar estado final")
    sp.add_argument("--wait-timeout", type=float, default=660.0, help="timeout de --wait en segundos")
    sp.set_defaults(func=cmd_do)

    sp = sub.add_parser("confirm", help="responder confirmación pendiente (approve|deny)")
    sp.add_argument("decision", choices=["approve", "deny"])
    sp.set_defaults(func=cmd_confirm)

    sp = sub.add_parser("resume", help="reanudar sesión pausada por input humano")
    sp.set_defaults(func=cmd_resume)

    sp = sub.add_parser("hotkey", help="hotkey vía socket (toggle|mode)")
    sp.add_argument("action", choices=["toggle", "mode"])
    sp.set_defaults(func=cmd_hotkey)

    sp = sub.add_parser("stop", help="kill switch vía socket del daemon")
    sp.set_defaults(func=cmd_stop)

    sp = sub.add_parser("daemon", help="daemon de sesión/control")
    sp.add_argument("--ensure", action="store_true", help="no duplicar si ya está corriendo")
    sp.add_argument(
        "--allow-no-evdev",
        action="store_true",
        help="modo test explícito: permitir sesiones aunque el monitor evdev no esté disponible",
    )
    sp.set_defaults(func=cmd_daemon)

    sp = sub.add_parser("overlay", help="overlay GTK4 + gtk4-layer-shell (skeleton)")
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

"""`qviendo` CLI entrypoint (v1a)."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import __version__
from .config import (
    PRIMARY_MODEL,
    PRIMARY_PROVIDER,
    default_capture_mode,
    overlay_socket_path,
)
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
    mode = "dry-run" if getattr(args, "dry_run", False) else "guide" if getattr(args, "guide", False) else "drive"
    capture_mode = getattr(args, "capture_mode", None) or (
        "window" if getattr(args, "private", False) else default_capture_mode()
    )
    try:
        reply = request_daemon(
            "do",
            instruction=instruction,
            mode=mode,
            capture_mode=capture_mode,
            timeout=5.0,
        )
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


def cmd_label(args) -> int:
    import math

    from .overlay import OverlayClient

    text = " ".join(args.text).strip()
    if not text:
        _print_json({"ok": False, "error": "texto vacío para label"})
        return 2
    if len(text) > 500:
        _print_json({"ok": False, "error": "texto demasiado largo (máx 500 chars)"})
        return 2
    ttl = int(args.ttl_ms)
    if not (100 <= ttl <= 30000):
        _print_json({"ok": False, "error": "ttl_ms debe estar en 100..30000"})
        return 2
    try:
        x = float(args.x)
        y = float(args.y)
    except (TypeError, ValueError):
        _print_json({"ok": False, "error": "x/y deben ser números finitos"})
        return 2
    if not (math.isfinite(x) and math.isfinite(y)) or abs(x) > 100000 or abs(y) > 100000:
        _print_json({"ok": False, "error": "x/y deben ser finitos y estar en -100000..100000"})
        return 2
    client = OverlayClient(overlay_socket_path(), timeout=0.8)
    if not client.ping(timeout=0.3):
        _print_json(
            {
                "ok": False,
                "error": "overlay no está corriendo",
                "hint": "iniciar `qviendo overlay` o verificar `qviendo overlay --check`",
            }
        )
        return 1
    sent = client.annotate(
        {
            "type": "annotate",
            "shape": "text",
            "x": x,
            "y": y,
            "label": text[:80],
            "ttl_ms": ttl,
        },
        frame_width=None,
        frame_height=None,
        timeout=0.8,
    )
    if not sent:
        _print_json(
            {
                "ok": False,
                "sent": False,
                "ttl_ms": ttl,
                "error": "el overlay rechazó la anotación",
                "hint": "verificar que el overlay esté activo y acepte anotaciones",
            }
        )
        return 1
    _print_json({"ok": True, "sent": True, "ttl_ms": ttl, "label_len": min(len(text), 80)})
    return 0


def cmd_open(args) -> int:
    from .local_actions import LocalActionError, open_target

    raw = " ".join(args.target).strip()
    try:
        result = open_target(raw)
    except LocalActionError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 2
    _print_json(result)
    return 0 if result.get("ok") else 1


def cmd_consent(args) -> int:
    from .userconfig import consent_path, read_consent, write_consent

    if getattr(args, "accept", False):
        info = write_consent(PRIMARY_MODEL, PRIMARY_PROVIDER, explicit_flag=True)
        _print_json({"ok": True, "written": True, "consent": info})
        return 0
    preview = {
        "accepted": True,
        "model": PRIMARY_MODEL,
        "provider": PRIMARY_PROVIDER,
        "frames_leave_device": True,
        "private_capture_option": "--private / capture_mode=window",
        "path": str(consent_path()),
        "existing": read_consent(),
    }
    _print_json(
        {
            "ok": True,
            "written": False,
            "requires_flag": "--accept",
            "would_write": preview,
            "hint": "ejecutar `qviendo consent --accept` para escribir ~/.config/qviendo/consent.json",
        }
    )
    return 0


def cmd_transcribe(args) -> int:
    from .stt import STTError, get_stt

    from .stt.groq import MAX_AUDIO_BYTES

    path = Path(args.file)
    try:
        if not path.is_file():
            _print_json({"ok": False, "error": f"archivo WAV no existe: {path}"})
            return 2
        st_size = path.stat().st_size
    except OSError as exc:
        _print_json({"ok": False, "error": f"no se pudo leer WAV: {type(exc).__name__}"})
        return 2
    if st_size <= 0:
        _print_json({"ok": False, "error": "archivo WAV vacío"})
        return 2
    if st_size > MAX_AUDIO_BYTES:
        _print_json(
            {
                "ok": False,
                "error": f"archivo WAV demasiado grande ({st_size} bytes; máx {MAX_AUDIO_BYTES})",
            }
        )
        return 2
    try:
        wav_bytes = path.read_bytes()
    except OSError as exc:
        _print_json({"ok": False, "error": f"no se pudo leer WAV: {type(exc).__name__}"})
        return 2
    try:
        stt = get_stt(getattr(args, "engine", None))
        text = stt.transcribe(wav_bytes, language=getattr(args, "language", "es"))
    except STTError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 1
    except Exception as exc:  # noqa: BLE001
        _print_json({"ok": False, "error": f"STT error: {type(exc).__name__}"})
        return 1
    finally:
        wav_bytes = b""
    out = {
        "ok": True,
        "text": text,
        "chars": len(text),
        "engine": getattr(stt, "name", "groq"),
        "model": getattr(stt, "model", None),
        "latency_ms": getattr(stt, "last_latency_ms", None),
    }
    _print_json(out)
    return 0


def cmd_listen(args) -> int:
    from .audio import AudioError, AudioRecorder
    from .stt import STTError, get_stt

    max_secs = min(20.0, max(0.1, float(args.max_secs)))
    recorder = AudioRecorder(
        max_seconds=max_secs,
        no_voice_seconds=float(args.no_voice_secs) if args.no_voice_secs else None,
        silence_seconds=float(args.silence_secs),
    )
    try:
        recorder.start()
    except AudioError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 1
    try:
        print("Escuchando… (Ctrl-C para cortar)", file=sys.stderr, flush=True)
        try:
            while not recorder.wait(0.1):
                pass
        except KeyboardInterrupt:
            pass
        wav = recorder.stop()
    except AudioError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 1
    import threading

    cancel_event = threading.Event()
    try:
        stt = get_stt(getattr(args, "engine", None))
        text = stt.transcribe(
            wav, language=getattr(args, "language", "es"), cancel_event=cancel_event
        )
    except KeyboardInterrupt:
        cancel_event.set()
        wav = b""
        _print_json({"ok": False, "error": "transcripción cancelada"})
        return 130
    except STTError as exc:
        _print_json({"ok": False, "error": str(exc)})
        return 1
    except Exception as exc:  # noqa: BLE001
        _print_json({"ok": False, "error": f"STT error: {type(exc).__name__}"})
        return 1
    finally:
        wav = b""
    out = {"ok": True, "text": text, "chars": len(text)}
    if args.run and text.strip():
        try:
            reply = request_daemon("do", instruction=text.strip(), timeout=5.0)
            out["sent_do"] = bool(reply.get("ok"))
            out["reply"] = reply
            if not reply.get("ok"):
                out["ok"] = False
                out["error"] = reply.get("error", "do rejected")
                _print_json(out)
                return 1
        except ControlUnavailable as exc:
            out["ok"] = False
            out["sent_do"] = False
            out["error"] = str(exc)
            out["hint"] = "daemon no activo; ejecutar `qviendo daemon --ensure`"
            _print_json(out)
            return 1
    _print_json(out)
    return 0 if out.get("ok") else 1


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

    backend = getattr(args, "backend", None)
    if args.check:
        info = check_overlay(backend=backend)
        info["socket"] = str(Path(args.socket) if args.socket else overlay_socket_path())
        info["dev_fallback_available"] = bool(info["gtk4"]["available"])
        _print_json(info)
        return 0 if info["ready"] else 1
    try:
        return run_overlay(dev=bool(args.dev), socket_path=args.socket, backend=backend)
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
    mode_group = sp.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="sólo mira/planea: una consulta al brain, valida+policy, anota en overlay, NO ejecuta ni confirma",
    )
    mode_group.add_argument(
        "--guide",
        action="store_true",
        help="como --dry-run pero explicando/guía paso a paso; nunca ejecuta acciones",
    )
    sp.add_argument(
        "--private",
        action="store_true",
        help="capturar sólo la ventana enfocada (capture_mode=window) en vez del output completo",
    )
    sp.add_argument(
        "--capture-mode",
        choices=["output", "window"],
        default=None,
        help="modo de captura explícito (output=output enfocado; window=sólo ventana enfocada)",
    )
    sp.set_defaults(func=cmd_do)

    sp = sub.add_parser("label", help="mostrar una anotación de texto en el overlay (sin daemon/brain/captura)")
    sp.add_argument("text", nargs="+", help="texto a mostrar (máx 80 chars visibles)")
    sp.add_argument("--ttl-ms", type=int, default=5000, help="duración de la anotación (100..30000 ms, default 5000)")
    sp.add_argument("--x", type=float, default=40.0, help="coordenada X en píxeles de pantalla")
    sp.add_argument("--y", type=float, default=80.0, help="coordenada Y en píxeles de pantalla")
    sp.set_defaults(func=cmd_label)

    sp = sub.add_parser("transcribe", help="transcribir un archivo WAV (STT Groq; no lo envía a acciones)")
    sp.add_argument("file", help="archivo WAV 16 kHz mono")
    sp.add_argument("--language", default="es", help="idioma ISO (default es)")
    sp.add_argument("--engine", default=None, help="engine STT (default groq)")
    sp.set_defaults(func=cmd_transcribe)

    sp = sub.add_parser("listen", help="grabar del micrófono (RAM, auto-silencio/Ctrl-C) y transcribir")
    sp.add_argument("--max-secs", type=float, default=20.0, help="duración máxima (máx 20 s)")
    sp.add_argument("--no-voice-secs", type=float, default=5.0, help="abortar si no hay voz en N s (0=desactivar)")
    sp.add_argument("--silence-secs", type=float, default=0.8, help="cortar tras N s de silencio luego de voz")
    sp.add_argument("--language", default="es", help="idioma ISO (default es)")
    sp.add_argument("--engine", default=None, help="engine STT (default groq)")
    sp.add_argument("--run", action="store_true", help="mandar el transcript como instrucción `do` al daemon")
    sp.set_defaults(func=cmd_listen)

    sp = sub.add_parser("open", help="abrir ruta/url/app con xdg-open (sin shell, sin modelo)")
    sp.add_argument("target", nargs="+", help="ruta, URL, alias files|downloads o app")
    sp.set_defaults(func=cmd_open)

    sp = sub.add_parser("consent", help="registrar consentimiento informativo en ~/.config/qviendo/consent.json")
    sp.add_argument("--accept", action="store_true", help="confirmar y escribir consent.json (sin flag sólo muestra qué se guardaría)")
    sp.set_defaults(func=cmd_consent)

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
    sp.add_argument(
        "--backend",
        choices=["layer-shell", "gtk-x11"],
        default=None,
        help="backend de ventanas explícito (auto: Wayland=layer-shell, X11/i3=gtk-x11)",
    )
    sp.add_argument("--socket", default=None, help="socket Unix alternativo para overlay.sock")
    sp.set_defaults(func=cmd_overlay)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

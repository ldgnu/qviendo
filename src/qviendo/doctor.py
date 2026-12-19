"""`qviendo doctor`: JSON environment report for v0.

Never prints env values, tokens or secret headers. Only presence/absence and
availability are reported; instructions are explicit for every blocker.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from . import __version__
from .compositor import probe as probe_compositor
from .config import FALLBACK_FREE_MODELS, PRIMARY_MODEL, PRIMARY_PROVIDER
from .executor import build_cul_env, find_cul_binary
from .human_input import evdev_status
from .overlay import LAYER_SHELL_INSTRUCTION, check_overlay

REQUIRED_BINARIES = {
    "grim": "Instalar grim (captura wlroots/River/qwertywm/Sway).",
    "wtype": "Instalar wtype (teclado Wayland).",
    "pw_record": "Instalar pipewire/pw-record (audio en v2).",
    "ffmpeg": "Instalar ffmpeg (normalización de audio en v2).",
}


def detect_session_type(env: dict | None = None) -> str:
    """Best-effort Wayland vs X11 session detection (no subprocess)."""
    src = os.environ if env is None else env
    if str(src.get("XDG_SESSION_TYPE", "")).lower() == "x11":
        return "x11"
    if src.get("WAYLAND_DISPLAY") and "x11" not in str(src.get("GDK_BACKEND", "")).lower():
        return "wayland"
    if src.get("I3SOCK"):
        return "x11"
    if src.get("DISPLAY"):
        return "x11"
    if str(src.get("XDG_SESSION_TYPE", "")).lower() == "wayland":
        return "wayland"
    return "wayland"


def _check(name: str, status: str, detail: dict | None = None, instruction: str | None = None, required: bool = True) -> dict:
    return {
        "status": status,
        "required": required,
        "detail": detail or {},
        "instruction": instruction,
    }


def _binary_check(binary: str, instruction: str) -> dict:
    path = shutil.which(binary)
    if path:
        return _check(binary, "ready", {"found": True, "path": path})
    return _check(binary, "blocked", {"found": False}, instruction)


def _compositor_check(session_type: str = "wayland") -> dict:
    """Window/output context via qwertywmctl, i3-msg, swaymsg or CUL."""
    errors: list[str] = []
    try:
        raw_info = probe_compositor(timeout=1.5)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"probe_compositor error: {type(exc).__name__}")
        raw_info = {}
    info = raw_info if isinstance(raw_info, dict) else {}
    raw_ctx = info.get("context")
    ctx = raw_ctx if isinstance(raw_ctx, dict) else {}
    raw_errors = info.get("errors")
    if isinstance(raw_errors, list):
        errors.extend(str(e)[:200] for e in raw_errors)
    focused = None
    if ctx:
        title = ctx.get("window_title")
        focused = {
            "app_id": ctx.get("app_id") if isinstance(ctx.get("app_id"), str) else None,
            "title_len": len(title) if isinstance(title, str) else None,
            "workspace": ctx.get("workspace"),
            "monitor": ctx.get("monitor"),
            "geometry": ctx.get("geometry"),
        }
    output = ctx.get("output")
    available = info.get("available") is True
    detail = {
        "compositor": info.get("compositor") if isinstance(info.get("compositor"), str) else "desconocido",
        "source": info.get("source") if isinstance(info.get("source"), str) else None,
        "available": available,
        "parseable": available,
        "qwertywmctl_present": info.get("qwertywmctl_present") is True,
        "i3msg_present": info.get("i3msg_present") is True,
        "swaymsg_present": info.get("swaymsg_present") is True,
        "swaymsg_required": False,
        "session_type": session_type,
        "focused_window": focused,
        "output": output if isinstance(output, dict) else None,
        "screen_count": ctx.get("screen_count") if isinstance(ctx.get("screen_count"), int) else None,
        "multiple_screens": ctx.get("multiple_screens") if isinstance(ctx.get("multiple_screens"), bool) else None,
        "errors": errors,
    }
    if session_type == "x11":
        if available and detail["compositor"] == "i3":
            return _check("compositor", "ready", detail)
        return _check(
            "compositor",
            "blocked",
            detail,
            "No se pudo obtener contexto de i3: verificar que i3 esté corriendo, "
            "`I3SOCK` y `i3-msg -t get_tree` / `i3-msg -t get_outputs` respondan.",
        )
    if available:
        return _check("compositor", "ready", detail)
    return _check(
        "compositor",
        "blocked",
        detail,
        "No se pudo obtener contexto de ventana: verificar `qwertywmctl get state` "
        "(qwertywm/River), `i3-msg -t get_tree` (i3), `swaymsg -t get_tree` (Sway) o "
        "`computer-use-linux doctor` (can_query_windows). En River sin qwertywmctl "
        "instalar qwertywm/weirctl; swaymsg NO es requerido si qwertywmctl responde.",
    )


def _uinput_check() -> dict:
    path = "/dev/uinput"
    if not os.path.exists(path):
        return _check(
            "uinput",
            "blocked",
            {"exists": False, "accessible": False},
            "Ejecutar scripts/install-system.sh (dry-run por defecto) para regla udev "
            "KERNEL==\"uinput\" GROUP=\"qviendo\" y modprobe uinput.",
        )
    try:
        fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        os.close(fd)
        return _check("uinput", "ready", {"exists": True, "accessible": True})
    except OSError as exc:
        return _check(
            "uinput",
            "blocked",
            {"exists": True, "accessible": False, "errno": exc.errno},
            "Dar permiso de escritura a /dev/uinput con scripts/install-system.sh --apply "
            "(grupo qviendo + regla udev, backup previo) y volver a iniciar sesión.",
        )


def _evdev_check() -> dict:
    mod = evdev_status()
    event_paths = sorted(Path("/dev/input").glob("event*"))
    readable = 0
    for p in event_paths:
        try:
            fd = os.open(str(p), os.O_RDONLY | os.O_NONBLOCK)
            os.close(fd)
            readable += 1
        except OSError:
            pass
    detail = {
        "module_available": bool(mod.get("available")),
        "module_error": mod.get("error"),
        "event_nodes": len(event_paths),
        "readable_event_nodes": readable,
    }
    if not mod.get("available"):
        return _check(
            "evdev",
            "blocked",
            detail,
            mod.get("instruction")
            or "Instalar dev-python/evdev (portage) y reintentar.",
        )
    if readable == 0:
        return _check(
            "evdev",
            "blocked",
            detail,
            "Sin permiso de lectura de /dev/input/event*: conceder ACL/logind o agregar "
            "el usuario al grupo input (requiere cerrar sesión; input permite keylogging, "
            "ver plan §9.3); mientras tanto la pausa por input humano queda deshabilitada.",
        )
    return _check("evdev", "ready", detail)


def _gtk_x11_overlay_check() -> dict:
    from .overlay import check_overlay

    info = check_overlay(backend="gtk-x11")
    if info.get("ready"):
        return _check(
            "gtk_x11_overlay",
            "ready",
            {
                "backend": "gtk-x11",
                "gtk4": info.get("gtk4", {}).get("available"),
                "gdkx11": info.get("gdkx11", {}).get("available"),
            },
        )
    detail = {
        "backend": "gtk-x11",
        "gtk4": info.get("gtk4", {}).get("available"),
        "gdkx11": info.get("gdkx11", {}).get("available"),
        "missing": info.get("missing", []),
        "errors": {
            "gtk4": info.get("gtk4", {}).get("error"),
            "gdkx11": info.get("gdkx11", {}).get("error"),
        },
    }
    return _check(
        "gtk_x11_overlay",
        "blocked",
        detail,
        info.get("instruction") or "Instalar GTK4 con backend X11 (GdkX11).",
    )


def _x11_capture_check() -> dict:
    maim = shutil.which("maim")
    ffmpeg = shutil.which("ffmpeg")
    detail = {
        "maim_present": bool(maim),
        "ffmpeg_present": bool(ffmpeg),
        "tool": "maim" if maim else ("ffmpeg-x11grab" if ffmpeg else None),
        "display_present": bool(os.environ.get("DISPLAY")),
    }
    if maim or ffmpeg:
        return _check("x11_capture", "ready", detail)
    return _check(
        "x11_capture",
        "blocked",
        detail,
        "Instalar captura X11: media-video/ffmpeg (con x11grab) o x11-misc/maim "
        "(por ejemplo `emerge media-video/ffmpeg`).",
    )


def _xdotool_check() -> dict:
    path = shutil.which("xdotool")
    if path:
        return _check("xdotool", "ready", {"found": True, "path": path})
    return _check(
        "xdotool",
        "blocked",
        {"found": False},
        "Instalar x11-apps/xdotool para input/ventanas X11 con CUL (`emerge x11-apps/xdotool`).",
    )


def _gtk_layer_shell_check() -> dict:
    info = check_overlay()
    if info["ready"]:
        return _check("gtk4_layer_shell", "ready", {"gtk4": True, "gtk4_layer_shell": True})
    detail = {
        "gtk4": info["gtk4"]["available"],
        "gtk4_layer_shell": info["gtk4_layer_shell"]["available"],
        "missing": info.get("missing", []),
        "errors": {
            "gtk4": info["gtk4"].get("error"),
            "gtk4_layer_shell": info["gtk4_layer_shell"].get("error"),
        },
    }
    return _check("gtk4_layer_shell", "blocked", detail, LAYER_SHELL_INSTRUCTION)


def _cul_check() -> dict:
    binary = find_cul_binary()
    if not binary:
        return _check(
            "computer_use_linux",
            "blocked",
            {"binary_found": False},
            "Instalar binario prebuilt verificado en ~/.local/bin/computer-use-linux "
            "o `cargo install computer-use-linux --locked` (ver plan §9.2).",
        )
    env = build_cul_env()
    try:
        proc = subprocess.run(
            [binary, "doctor"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
            check=False,
            env=env,
        )
    except FileNotFoundError:
        return _check(
            "computer_use_linux",
            "blocked",
            {"binary_found": False},
            "Instalar computer-use-linux en ~/.local/bin.",
        )
    except subprocess.TimeoutExpired:
        return _check(
            "computer_use_linux",
            "blocked",
            {"binary_found": True, "binary": binary, "timeout": True},
            "`computer-use-linux doctor` excedió el timeout; reintentar manualmente "
            "en la sesión gráfica.",
        )
    try:
        report = json.loads(proc.stdout.decode("utf-8", "replace"))
    except Exception:
        return _check(
            "computer_use_linux",
            "blocked",
            {
                "binary_found": True,
                "binary": binary,
                "exit_code": proc.returncode,
                "json_parse_error": True,
            },
            "`computer-use-linux doctor` no devolvió JSON; ejecutarlo manualmente "
            "para ver el diagnóstico.",
        )
    readiness_raw = report.get("readiness") if isinstance(report, dict) else None
    readiness = readiness_raw if isinstance(readiness_raw, dict) else {}
    keys = (
        "can_register_mcp_tools",
        "can_build_accessibility_tree",
        "can_send_development_input",
        "can_query_windows",
        "can_capture_screenshots",
    )
    summary = {k: readiness.get(k) for k in keys if k in readiness}
    blockers = list(readiness.get("blockers") or [])
    # v1 uses coordinate clicks: AT-SPI tree absence is a warning, not a blocker.
    required_capabilities = (
        "can_register_mcp_tools",
        "can_send_development_input",
        "can_query_windows",
    )
    missing_capabilities = [
        k for k in required_capabilities if readiness.get(k) is not True
    ]
    required_ok = not missing_capabilities
    warnings = list(readiness.get("warnings") or [])
    atspi_ok = readiness.get("can_build_accessibility_tree") is True
    if not atspi_ok:
        warnings.append(
            "AT-SPI accessibility tree no disponible; clics/tipeo por coordenada siguen "
            "funcionando (v1 no depende de árbol AT-SPI)."
        )

    def _blocker_text(item) -> str:
        if isinstance(item, dict):
            for key in ("message", "detail", "reason", "code"):
                value = item.get(key)
                if value:
                    return str(value)
            return json.dumps(item, ensure_ascii=False, sort_keys=True)
        return str(item)

    def _is_atspi_blocker(text: str) -> bool:
        low = text.lower()
        return any(
            token in low
            for token in ("at-spi", "atspi", "accessibility", "a11y", "toolkit-accessibility")
        )

    def _is_activation_blocker(text: str) -> bool:
        low = text.lower()
        return (
            "exact window activation" in low
            or ("window activation" in low and "unavailable" in low)
            or ("window_id/title" in low and "cannot be verified" in low)
        )

    blocker_texts = [_blocker_text(b).strip() for b in blockers]
    blocker_texts = [text for text in blocker_texts if text]
    atspi_blockers = [text for text in blocker_texts if _is_atspi_blocker(text)]
    activation_blockers = [
        text for text in blocker_texts if _is_activation_blocker(text)
    ]
    remaining_blockers = [
        text
        for text in blocker_texts
        if not _is_atspi_blocker(text) and not _is_activation_blocker(text)
    ]
    for text in atspi_blockers:
        warnings.append(f"Blocker AT-SPI tratado como warning (v1 usa coordenadas): {text}")
    # River/qwertywm has no exact window activation: qviendo relies on the real
    # focused_window and launches the sandbox focused. Treat this specific CUL
    # blocker as a warning only when all required capabilities are present.
    exact_activation = not bool(activation_blockers)
    if required_ok:
        for text in activation_blockers:
            warnings.append(
                "Activación exacta por window_id no disponible en este compositor "
                f"(River/qwertywm); se usa focused_window/foco real: {text}"
            )
        other_blockers = remaining_blockers
    else:
        other_blockers = remaining_blockers + activation_blockers

    detail = {
        "binary_found": True,
        "binary": binary,
        "exit_code": proc.returncode,
        "readiness": summary,
        "blockers": blockers,
        "atspi_blockers": atspi_blockers,
        "activation_blockers": activation_blockers,
        "exact_activation": exact_activation,
        "other_blockers": other_blockers,
        "missing_capabilities": missing_capabilities,
        "atspi_available": atspi_ok,
        "warnings": warnings,
    }
    if required_ok and not other_blockers:
        return _check("computer_use_linux", "ready", detail)
    if other_blockers:
        instruction = readiness.get("recommended_next_step") or (
            "Resolver blockers de `computer-use-linux doctor`: "
            + "; ".join(other_blockers)
            + ". Revisar `computer-use-linux doctor` y `computer-use-linux setup`."
        )
        if missing_capabilities:
            instruction += (
                " Capacidades requeridas faltantes: "
                + ", ".join(missing_capabilities)
                + "."
            )
        return _check("computer_use_linux", "blocked", detail, instruction)
    instruction = readiness.get("recommended_next_step") or (
        "Habilitar capacidades requeridas de computer-use-linux: "
        + ", ".join(missing_capabilities)
        + ". Revisar `computer-use-linux doctor` y `computer-use-linux setup`."
    )
    return _check("computer_use_linux", "blocked", detail, instruction)


def _run_opencode_models() -> tuple[list[dict] | None, str | None]:
    binary = shutil.which("opencode")
    if not binary:
        return None, "opencode no encontrado en PATH; instalar/actualizar opencode v2."
    try:
        proc = subprocess.run(
            [binary, "api", "GET", "/api/model"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "API local de opencode no respondió en 15s; ejecutar `opencode service status/start`."
    if proc.returncode != 0:
        return None, (
            "API local de opencode no accesible (¿servicio caído?); ejecutar "
            "`opencode service status` y `opencode service start`."
        )
    try:
        payload = json.loads(proc.stdout.decode("utf-8", "replace"))
    except Exception:
        return None, "Respuesta de `opencode api GET /api/model` no es JSON; revisar opencode."
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return None, "`/api/model` no devolvió lista de modelos; revisar versión de opencode."
    return data, None


def _opencode_checks() -> dict:
    models, error = _run_opencode_models()
    if models is None:
        instruction = error or "API local de opencode no accesible."
        api_check = _check("opencode_api", "blocked", {"reachable": False}, instruction)
        primary_check = _check(
            "opencode_model_primary",
            "blocked",
            {"model": PRIMARY_MODEL, "provider": PRIMARY_PROVIDER},
            "Depende de opencode_api: iniciar el servicio de opencode v2.",
        )
        fallback_check = _check(
            "opencode_fallbacks",
            "blocked",
            {"models": list(FALLBACK_FREE_MODELS)},
            "Depende de opencode_api: iniciar el servicio de opencode v2.",
        )
        return {
            "opencode_api": api_check,
            "opencode_model_primary": primary_check,
            "opencode_fallbacks": fallback_check,
        }

    index: dict[tuple[str, str], dict] = {}
    for m in models:
        if isinstance(m, dict):
            index[(str(m.get("providerID")), str(m.get("modelID") or m.get("id")))] = m

    primary = index.get((PRIMARY_PROVIDER, PRIMARY_MODEL))
    api_detail = {
        "reachable": True,
        "models_count": len(models),
        "opencode_go_models": sum(
            1 for m in models if isinstance(m, dict) and m.get("providerID") == "opencode-go"
        ),
    }
    api_check = _check("opencode_api", "ready", api_detail)

    if primary:
        caps = primary.get("capabilities") or {}
        inputs = list(caps.get("input") or [])
        primary_detail = {
            "found": True,
            "provider": PRIMARY_PROVIDER,
            "model": PRIMARY_MODEL,
            "input_modalities": inputs,
            "supports_image": "image" in inputs,
            "tools_capability": bool(caps.get("tools")),
            "context_limit": (primary.get("limit") or {}).get("context"),
        }
        if "image" not in inputs:
            primary_check = _check(
                "opencode_model_primary",
                "blocked",
                primary_detail,
                "El modelo primario no anuncia input image; revisar /api/model antes de v1.",
            )
        else:
            primary_check = _check("opencode_model_primary", "ready", primary_detail)
    else:
        primary_check = _check(
            "opencode_model_primary",
            "blocked",
            {"found": False, "provider": PRIMARY_PROVIDER, "model": PRIMARY_MODEL},
            "Confirmar auth/OAuth de opencode-go y que /api/model exponga el modelo; "
            "revisar `opencode service status`.",
        )

    found_fallbacks = []
    missing_fallbacks = []
    for fb in FALLBACK_FREE_MODELS:
        m = index.get((PRIMARY_PROVIDER, fb))
        if m:
            found_fallbacks.append(fb)
        else:
            missing_fallbacks.append(fb)
    fallback_detail = {
        "found": found_fallbacks,
        "missing": missing_fallbacks,
        "expected": list(FALLBACK_FREE_MODELS),
    }
    if missing_fallbacks:
        fallback_check = _check(
            "opencode_fallbacks",
            "blocked",
            fallback_detail,
            "Faltan modelos free de fallback en /api/model; actualizar opencode o "
            "revisar auth de opencode-go.",
        )
    else:
        fallback_check = _check("opencode_fallbacks", "ready", fallback_detail)

    return {
        "opencode_api": api_check,
        "opencode_model_primary": primary_check,
        "opencode_fallbacks": fallback_check,
    }


def _opencode_loopback_check() -> dict:
    """Check that the running opencode server is bound to loopback only."""
    binary = shutil.which("opencode")
    if not binary:
        return _check(
            "opencode_loopback",
            "blocked",
            {"determined": False, "reason": "opencode binary not found"},
            "Instalar opencode v2 y verificar que `opencode service status` reporte loopback.",
            required=True,
        )
    try:
        proc = subprocess.run(
            [binary, "service", "status"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=8,
            check=False,
        )
        raw = proc.stdout.decode("utf-8", "replace").strip().splitlines()
        url = raw[0].strip() if raw else ""
    except Exception as exc:  # noqa: BLE001
        return _check(
            "opencode_loopback",
            "blocked",
            {"determined": False, "error": str(exc)},
            "No se pudo consultar `opencode service status`; iniciar/revisar el servicio "
            "de opencode v2 y reintentar.",
            required=True,
        )
    parsed = urlparse(url if "://" in url else f"http://{url}")
    host = parsed.hostname or ""
    port = parsed.port
    loopback = host in ("127.0.0.1", "localhost", "::1")
    detail = {"determined": bool(host), "host": host, "port": port, "loopback": loopback}
    if loopback:
        return _check("opencode_loopback", "ready", detail, None, required=True)
    if not host:
        return _check(
            "opencode_loopback",
            "blocked",
            detail,
            "No se pudo determinar el host de `opencode service status`; verificar el "
            "servicio de opencode v2 y que escuche en 127.0.0.1.",
            required=True,
        )
    return _check(
        "opencode_loopback",
        "blocked",
        detail,
        "Server opencode no está en loopback; reiniciar con `--hostname 127.0.0.1` "
        "o usar el server dedicado de qviendo.",
        required=True,
    )


def _opencode_dedicated_check() -> dict:
    """Informative check of qviendo's private OpenCode data dir/credentials.

    Never reads or prints credential contents; only directory mode, config file
    presence/validity and a boolean credential-row existence via read-only query.
    Optional: does not block doctor.
    """
    from .opencode_server import _data_dir_for, _dir_mode, _own_credential_count, private_data_home

    root = private_data_home()
    data_dir = _data_dir_for(root)
    profile = Path(__file__).resolve().parents[2] / "contrib" / "opencode" / "qviendo.json"
    profile_ok = False
    try:
        cfg = json.loads(profile.read_text(encoding="utf-8"))
        profile_ok = isinstance(cfg, dict) and cfg.get("default_agent") == "qviendo"
    except Exception:
        profile_ok = False
    db = data_dir / "opencode.db"
    creds = _own_credential_count(data_dir)
    detail = {
        "private_data_home": str(root),
        "data_dir_exists": data_dir.is_dir(),
        "data_dir_mode": _dir_mode(root),
        "db_exists": db.is_file(),
        "credentials_present": creds > 0,
        "credentials_checked_without_values": True,
        "profile_path": str(profile),
        "profile_valid": profile_ok,
        "wal_cleanup_per_turn": True,
        "credential_logged": False,
    }
    ok = data_dir.is_dir() and db.is_file() and creds > 0 and profile_ok
    if ok:
        return _check("opencode_dedicated", "ready", detail, None, required=False)
    return _check(
        "opencode_dedicated",
        "optional",
        detail,
        "Provisionar el data dir privado con `PYTHONPATH=src python3 -m qviendo.opencode_server --provision` "
        "(importa credenciales opencode silenciosamente) o `scripts/opencode-dedicated.sh` lo hace al arrancar.",
        required=False,
    )


def _data_destination_check() -> dict:
    """Informational privacy/data-destination check (no network calls)."""
    from .userconfig import consent_accepted, consent_path

    detail = {
        "provider": PRIMARY_PROVIDER,
        "model": PRIMARY_MODEL,
        "model_ref": f"{PRIMARY_PROVIDER}/{PRIMARY_MODEL}",
        "destination": "suscripción opencode-go configurada en OpenCode",
        "frames_leave_device": True,
        "network_calls": False,
        "private_capture_option": "--private (capture_mode=window: sólo ventana enfocada)",
        "per_app_notes_option": "~/.config/qviendo/apps.json",
        "consent_file": str(consent_path()),
        "consent_recorded": consent_accepted(),
    }
    return _check(
        "data_destination",
        "optional",
        detail,
        "Los frames de pantalla se envían a tu suscripción opencode-go "
        f"({PRIMARY_PROVIDER}/{PRIMARY_MODEL}); podés usar `qviendo do --private` "
        "(modo ventana) para limitar la captura. Registrar consentimiento con "
        "`qviendo consent --accept` (informativo; todavía no bloquea `do`).",
        required=False,
    )


def _gpu_check() -> dict:
    """Informational GPU presence check (lspci / sysfs DRM / rocm-smi)."""
    render_nodes = sorted(str(p) for p in Path("/sys/class/drm").glob("renderD*"))
    cards = sorted(str(p) for p in Path("/sys/class/drm").glob("card[0-9]*"))
    lspci = shutil.which("lspci")
    rocm_smi = shutil.which("rocm-smi")
    detail = {
        "drm_cards": len(cards),
        "render_nodes": render_nodes,
        "lspci_present": bool(lspci),
        "rocm_smi_present": bool(rocm_smi),
        "present": bool(render_nodes or cards or lspci),
    }
    return _check("gpu", "optional", detail, None, required=False)


def run_doctor() -> dict:
    checks: dict[str, dict] = {}
    session_type = detect_session_type()
    checks["session"] = _check(
        "session",
        "optional",
        {"type": session_type, "wayland": session_type == "wayland", "x11": session_type == "x11"},
        None,
        required=False,
    )
    if session_type == "x11":
        # X11/i3: grim, wtype and gtk4-layer-shell are NOT required.
        checks["pw_record"] = _binary_check("pw_record", REQUIRED_BINARIES["pw_record"])
        checks["x11_capture"] = _x11_capture_check()
        checks["xdotool"] = _xdotool_check()
        checks["gtk_x11_overlay"] = _gtk_x11_overlay_check()
        checks["compositor"] = _compositor_check(session_type="x11")
    else:
        for name, instruction in REQUIRED_BINARIES.items():
            binary = name.replace("_", "-") if name == "pw_record" else name
            checks[name] = _binary_check(binary, instruction)
        checks["gtk4_layer_shell"] = _gtk_layer_shell_check()
        checks["compositor"] = _compositor_check(session_type="wayland")
    checks["uinput"] = _uinput_check()
    checks["evdev"] = _evdev_check()
    checks["computer_use_linux"] = _cul_check()
    checks.update(_opencode_checks())
    checks["opencode_loopback"] = _opencode_loopback_check()
    checks["opencode_dedicated"] = _opencode_dedicated_check()
    checks["data_destination"] = _data_destination_check()
    checks["gpu"] = _gpu_check()
    freellm_present = bool(os.environ.get("FREELLMAPI_API_KEY"))
    checks["freellmapi_api_key"] = _check(
        "freellmapi_api_key",
        "optional",
        {"present": freellm_present, "value_read_or_printed": False},
        None,
        required=False,
    )

    blockers = [
        name
        for name, c in checks.items()
        if c.get("required") and c.get("status") == "blocked"
    ]
    unexplained = [n for n in blockers if not checks[n].get("instruction")]
    exit_code = 0 if not unexplained else 1
    return {
        "schema": 1,
        "app": "qviendo",
        "version": __version__,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "overall": {
            "ready": not blockers,
            "status": "ready" if not blockers else "blocked",
            "blockers": blockers,
            "all_blockers_have_instructions": not unexplained,
            "exit_code": exit_code,
        },
        "checks": checks,
    }


__all__ = ["run_doctor"]

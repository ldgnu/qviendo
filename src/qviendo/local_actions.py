"""Local no-model actions: `qviendo open` helper and validation."""
from __future__ import annotations

import subprocess
from pathlib import Path
from urllib.parse import urlsplit

_ALLOWED_URL_SCHEMES = {"http", "https", "mailto"}


class LocalActionError(ValueError):
    """Invalid local action argument."""


def resolve_open_target(raw: str) -> str:
    """Validate and normalize the argument for ``xdg-open`` (no shell)."""
    if not isinstance(raw, str):
        raise LocalActionError("argumento inválido")
    value = raw.strip()
    if not value:
        raise LocalActionError("argumento vacío")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise LocalActionError("argumento contiene caracteres de control")
    if value.startswith("-"):
        raise LocalActionError("argumento no puede empezar con '-'")
    if len(value) > 4096:
        raise LocalActionError("argumento demasiado largo")
    if value == "files":
        return str(Path.home())
    if value == "downloads":
        for name in ("Descargas", "Downloads"):
            candidate = Path.home() / name
            if candidate.is_dir():
                return str(candidate)
        raise LocalActionError("no existe ~/Descargas ni ~/Downloads")
    parsed = urlsplit(value)
    if parsed.scheme:
        scheme = parsed.scheme.lower()
        if scheme not in _ALLOWED_URL_SCHEMES:
            raise LocalActionError(
                f"esquema no permitido: {scheme!r} (sólo http, https, mailto)"
            )
        if scheme in ("http", "https"):
            if not parsed.netloc:
                raise LocalActionError(f"URL inválida (falta host): {value!r}")
        elif scheme == "mailto" and not parsed.path.strip():
            raise LocalActionError("dirección mailto vacía")
        return value
    path = Path(value).expanduser()
    if not path.exists():
        raise LocalActionError(f"ruta local no existe: {value}")
    return str(path)


def open_target(raw: str, *, runner=None, timeout: float = 10.0) -> dict:
    target = resolve_open_target(raw)
    runner = runner or subprocess.run
    try:
        proc = runner(
            ["xdg-open", target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        return {"ok": False, "target": target, "error": "xdg-open no encontrado"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "target": target, "error": "xdg-open timeout"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "target": target, "error": type(exc).__name__}
    return {
        "ok": getattr(proc, "returncode", 1) == 0,
        "target": target,
        "returncode": getattr(proc, "returncode", None),
    }


__all__ = ["LocalActionError", "open_target", "resolve_open_target"]

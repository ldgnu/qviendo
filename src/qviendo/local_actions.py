"""Local no-model actions: `qviendo open` helper and validation."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

from .actions import open_app_name_error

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


_FIELD_CODE_RE = re.compile(r"%[fFuUdDnNickvm]")


def _applications_dirs(apps_dirs=None) -> list[Path]:
    if apps_dirs is not None:
        return [Path(p) for p in apps_dirs]
    dirs: list[Path] = []
    xdg_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    dirs.append(Path(xdg_home) / "applications")
    raw_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    for base in raw_dirs.split(":"):
        if base.strip():
            dirs.append(Path(base.strip()) / "applications")
    dirs.append(Path.home() / ".local" / "share" / "flatpak" / "exports" / "share" / "applications")
    dirs.append(Path("/var/lib/flatpak/exports/share/applications"))
    out: list[Path] = []
    seen: set[str] = set()
    for d in dirs:
        key = str(d)
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return out


def _parse_desktop_entry(path: Path, base_dir: Path) -> dict | None:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    section = None
    fields: dict[str, list[str]] = defaultdict(list)
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section != "Desktop Entry" or "=" not in line:
            continue
        key, value = line.split("=", 1)
        fields[key.strip()].append(value.strip())
    entry_type = (fields.get("Type") or ["Application"])[0]
    if entry_type and entry_type != "Application":
        return None
    if any(v.lower() == "true" for v in fields.get("Hidden", [])):
        return None
    execs = [v for v in fields.get("Exec", []) if v]
    if not execs:
        return None
    names: list[str] = []
    for key, vals in fields.items():
        if key == "Name" or key.startswith("Name["):
            names.extend(v for v in vals if v)
    try:
        rel = path.relative_to(base_dir).with_suffix("")
        desktop_id = "-".join(rel.parts)
    except Exception:
        desktop_id = path.stem
    return {
        "id": desktop_id,
        "stem": path.stem,
        "path": str(path),
        "names": names,
        "exec": execs[0],
    }


def _iter_desktop_entries(apps_dirs=None) -> list[dict]:
    entries: list[dict] = []
    seen_ids: set[str] = set()
    for base in _applications_dirs(apps_dirs):
        try:
            files = sorted(base.rglob("*.desktop"))
        except OSError:
            continue
        for path in files:
            entry = _parse_desktop_entry(path, base)
            if entry is None:
                continue
            key = entry["id"].lower()
            if key in seen_ids:
                continue
            seen_ids.add(key)
            entries.append(entry)
    return entries


def _exec_basename(exec_line: str) -> str:
    try:
        argv = shlex.split(exec_line, posix=True)
    except ValueError:
        return ""
    if not argv:
        return ""
    return os.path.basename(argv[0]).lower()


def resolve_app_desktop(name: str, apps_dirs=None) -> dict:
    """Resolve an app query against .desktop files (id/Name/Name[*]/Exec)."""
    err = open_app_name_error(name)
    if err:
        raise LocalActionError(err.replace("name: ", ""))
    query = str(name).strip().lower()
    if query.endswith(".desktop"):
        query = query[:-8]
    best = None
    for entry in _iter_desktop_entries(apps_dirs):
        fields = [
            entry["id"].lower(),
            entry["stem"].lower(),
            _exec_basename(entry["exec"]),
        ]
        fields.extend(n.strip().lower() for n in entry["names"] if n.strip())
        score = None
        for field in fields:
            if not field:
                continue
            if field == query:
                score = 0
                break
            if field.startswith(query):
                score = 1 if score is None else min(score, 1)
            elif query in field:
                score = 2 if score is None else min(score, 2)
        if score is not None:
            rank = (score, entry["id"].lower())
            if best is None or rank < best[0]:
                best = (rank, entry)
    if best is None:
        raise LocalActionError(f"aplicación .desktop no encontrada: {name!r}")
    return best[1]


def _desktop_exec_argv(entry: dict) -> list[str]:
    try:
        tokens = shlex.split(entry["exec"], posix=True)
    except ValueError as exc:
        raise LocalActionError("Exec= inválido en .desktop") from exc
    argv: list[str] = []
    for tok in tokens:
        if re.fullmatch(r"%[fFuUdDnNickvm]", tok):
            continue
        cleaned = _FIELD_CODE_RE.sub("", tok)
        if cleaned == "" and tok.startswith("%"):
            continue
        if cleaned != tok and cleaned.endswith("="):
            continue
        argv.append(cleaned)
    if not argv or not argv[0]:
        raise LocalActionError("Exec= vacío en .desktop")
    base = os.path.basename(argv[0]).lower()
    if base in ("sh", "bash", "dash", "zsh", "fish", "ksh", "csh") and any(
        a in ("-c", "-lc", "-ec") for a in argv[1:]
    ):
        raise LocalActionError("Exec= usa shell; no permitido")
    return argv


def launch_app(
    name: str,
    *,
    apps_dirs=None,
    timeout: float = 5.0,
    which=None,
    popen_factory=None,
) -> dict:
    """Launch an app via gtk-launch or safe shlex-parsed .desktop Exec (no shell)."""
    try:
        entry = resolve_app_desktop(name, apps_dirs)
    except LocalActionError as exc:
        return {"ok": False, "error": str(exc)}
    which_fn = which or shutil.which
    gtk_launch = which_fn("gtk-launch")
    use_gtk = bool(gtk_launch)
    if use_gtk:
        cmd = [gtk_launch, entry["id"]]
    else:
        try:
            cmd = _desktop_exec_argv(entry)
        except LocalActionError as exc:
            return {"ok": False, "error": str(exc), "desktop_id": entry["id"]}
    factory = popen_factory or subprocess.Popen
    try:
        proc = factory(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except FileNotFoundError:
        return {
            "ok": False,
            "error": f"ejecutable no encontrado: {os.path.basename(cmd[0])}",
            "desktop_id": entry["id"],
        }
    except OSError as exc:
        return {"ok": False, "error": f"no se pudo lanzar: {type(exc).__name__}", "desktop_id": entry["id"]}
    wait_timeout = max(0.05, float(timeout)) if use_gtk else min(0.2, max(0.05, float(timeout)))
    try:
        rc = proc.wait(timeout=wait_timeout)
    except subprocess.TimeoutExpired:
        if use_gtk:
            try:
                proc.kill()
            except Exception:
                pass
            return {"ok": False, "error": "gtk-launch timeout", "desktop_id": entry["id"]}
        return {"ok": True, "desktop_id": entry["id"], "detached": True, "command": cmd}
    except Exception:
        return {"ok": True, "desktop_id": entry["id"], "detached": True, "command": cmd}
    return {
        "ok": rc == 0,
        "desktop_id": entry["id"],
        "returncode": rc,
        "command": cmd,
    }


__all__ = [
    "LocalActionError",
    "launch_app",
    "open_target",
    "resolve_app_desktop",
    "resolve_open_target",
]

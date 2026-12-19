"""Multi-compositor window/output context for qviendo.

Sources, in priority order:
  1. ``qwertywmctl get state`` (qwertywm / River 0.5.2): JSON with focused
     window, outputs, workspaces and window geometry.
  2. ``i3-msg -t get_tree`` + ``i3-msg -t get_outputs`` (i3 / X11).
  3. ``swaymsg -t get_tree`` (Sway / Wayland).
  4. ``computer-use-linux`` MCP ``focused_window`` (wlr-foreign-toplevel):
     window app_id/title only, no geometry/output.

i3 geometry note: ``rect`` is the container's global rect; ``window_rect`` is
the client window rect relative to ``rect`` (border/decoration offset). Global
client geometry is ``x = rect.x + window_rect.x, y = rect.y + window_rect.y,
width = window_rect.width, height = window_rect.height`` (falls back to rect
when window_rect is missing/invalid). sway uses the same i3 IPC tree schema.

No source is required at import time; ``probe()`` always returns a report with
the detected compositor (``qwertywm`` / ``river`` / ``sway`` / ``desconocido``)
and ``window_context()`` returns ``{}`` when no source is available. JSON from
compositors is untrusted input: wrong types are ignored/rejected, never raised.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

QVERTYWMCONTROL = "qwertywmctl"
I3MSG = "i3-msg"
SWAYMSG = "swaymsg"


def _cmd_timeout(timeout: float) -> float:
    return max(0.2, float(timeout))


def _is_num(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _num(value: Any, default: Any = None) -> Any:
    return value if _is_num(value) else default


def _text(value: Any, default: Any = None) -> str | None:
    return value if isinstance(value, str) else default


def _label(value: Any) -> Any:
    if isinstance(value, str):
        return value
    if _is_num(value):
        return value
    return None


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _sanitize_rect(raw: Any) -> dict:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key in ("x", "y", "width", "height"):
        if key in raw:
            out[key] = _num(raw.get(key))
    return out


def _geometry(source: dict) -> dict:
    width_raw = _num(source.get("width"))
    height_raw = _num(source.get("height"))
    actual_w = _num(source.get("actual_width"))
    actual_h = _num(source.get("actual_height"))
    width = actual_w if actual_w is not None else width_raw
    height = actual_h if actual_h is not None else height_raw
    return {
        "x": _num(source.get("x")),
        "y": _num(source.get("y")),
        "width": width,
        "height": height,
        "actual_width": actual_w if actual_w is not None else width,
        "actual_height": actual_h if actual_h is not None else height,
    }


def _node_geometry(node: dict) -> dict:
    """Global client geometry from an i3/sway IPC node.

    i3 semantics: ``rect`` global container rect; ``window_rect`` relative to
    the container's rect. Result: x=rect.x+window_rect.x, y=rect.y+window_rect.y,
    width=window_rect.width, height=window_rect.height; fallback to rect.
    """
    rect = _sanitize_rect(node.get("rect"))
    wr = _sanitize_rect(node.get("window_rect"))
    rect_ok = all(_is_num(rect.get(k)) for k in ("x", "y", "width", "height"))
    wr_ok = all(_is_num(wr.get(k)) for k in ("x", "y", "width", "height"))
    if rect_ok and wr_ok and wr["width"] > 0 and wr["height"] > 0:
        x = rect["x"] + wr["x"]
        y = rect["y"] + wr["y"]
        w = wr["width"]
        h = wr["height"]
    elif rect_ok:
        x, y, w, h = rect["x"], rect["y"], rect["width"], rect["height"]
    elif wr_ok:
        x, y, w, h = wr["x"], wr["y"], wr["width"], wr["height"]
    else:
        x = y = w = h = None
    return {
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "actual_width": w,
        "actual_height": h,
    }


def _node_app_id(node: dict) -> str | None:
    app = _text(node.get("app_id"))
    if app:
        return app
    props = node.get("window_properties")
    if isinstance(props, dict):
        cls = _text(props.get("class"))
        if cls:
            return cls.lower()
        inst = _text(props.get("instance"))
        if inst:
            return inst.lower()
    return None


def _node_title(node: dict) -> str | None:
    title = _text(node.get("name"))
    if title:
        return title
    props = node.get("window_properties")
    if isinstance(props, dict):
        return _text(props.get("title"))
    return None


def _output_rect_of(output: dict | None) -> dict | None:
    if not isinstance(output, dict):
        return None
    if not all(_is_num(output.get(k)) for k in ("x", "y", "width", "height")):
        return None
    return {
        "x": output["x"],
        "y": output["y"],
        "width": output["width"],
        "height": output["height"],
    }


def _parse_i3_outputs(outputs_payload: Any) -> list[dict]:
    items = outputs_payload if isinstance(outputs_payload, list) else []
    out: list[dict] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        name = _text(raw.get("name"))
        if not name:
            continue
        rect = _sanitize_rect(raw.get("rect"))
        x, y, w, h = rect.get("x"), rect.get("y"), rect.get("width"), rect.get("height")
        out.append(
            {
                "name": name,
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "workspace": None,
                "focused": False,
                "active": raw.get("active") is True,
                "primary": raw.get("primary") is True,
                "usable": {"x": x, "y": y, "width": w, "height": h},
            }
        )
    return out


def _detect_river() -> bool:
    for key in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"):
        if "river" in str(os.environ.get(key, "")).lower():
            return True
    if shutil.which("riverctl"):
        return True
    try:
        for comm in Path("/proc").glob("[0-9]*/comm"):
            try:
                if comm.read_text(encoding="utf-8", errors="replace").strip() == "river":
                    return True
            except OSError:
                continue
    except Exception:
        pass
    return False


def detect_compositor_name() -> str:
    """Best-effort compositor name for reporting, without running commands."""
    for key in ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"):
        value = str(os.environ.get(key, "")).lower()
        if "qwertywm" in value or "weir" in value:
            return "qwertywm"
        if "river" in value:
            return "river"
        if "sway" in value:
            return "sway"
        if "i3" in value:
            return "i3"
    if os.environ.get("I3SOCK") and shutil.which(I3MSG):
        return "i3"
    if _detect_river():
        return "river"
    if shutil.which(QVERTYWMCONTROL):
        return "qwertywm"
    if os.environ.get("SWAYSOCK") and shutil.which(SWAYMSG):
        return "sway"
    return "desconocido"


def parse_qwertywm_state(state: Any) -> dict | None:
    """Convert validated ``qwertywmctl get state`` JSON to a context dict.

    Returns ``None`` if the payload is not a qwertywm/weir state object.
    Untrusted fields with unexpected types are ignored/sanitized.
    """
    if not isinstance(state, dict):
        return None
    if "windows" not in state and "focused_window" not in state:
        return None
    windows_raw = state.get("windows")
    if windows_raw is not None and not isinstance(windows_raw, list):
        return None
    windows = [w for w in _as_list(windows_raw) if isinstance(w, dict)]

    ws_outputs: dict[str, str] = {}
    for ws in _as_list(state.get("workspaces")):
        if not isinstance(ws, dict):
            continue
        ws_name = _label(ws.get("name"))
        ws_out = _text(ws.get("output"))
        if ws_name is not None and ws_out:
            ws_outputs[str(ws_name)] = ws_out

    outputs: list[dict] = []
    focused_output: dict = {}
    focused_output_name = _text(state.get("focused_output"))
    for out in _as_list(state.get("outputs")):
        if not isinstance(out, dict):
            continue
        name = _text(out.get("name"))
        x = _num(out.get("x"))
        y = _num(out.get("y"))
        width = _num(out.get("width"))
        height = _num(out.get("height"))
        usable_raw = out.get("usable")
        usable = usable_raw if isinstance(usable_raw, dict) else {}
        item = {
            "name": name,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
            "workspace": _label(out.get("workspace")),
            "focused": (out.get("focused") is True)
            or (name is not None and name == focused_output_name),
            "usable": {
                "x": _num(usable.get("x"), x),
                "y": _num(usable.get("y"), y),
                "width": _num(usable.get("width"), width),
                "height": _num(usable.get("height"), height),
            },
        }
        outputs.append(item)
        if item["focused"] and not focused_output:
            focused_output = item
    if not focused_output and outputs:
        focused_output = outputs[0]

    focused_id = _num(state.get("focused_window"))
    focused: dict | None = None
    if focused_id is not None:
        for w in windows:
            wid = _num(w.get("id"))
            if wid is not None and wid == focused_id:
                focused = w
                break
    if focused is None:
        for w in windows:
            if w.get("focused") is True:
                focused = w
                break

    workspace: Any = None
    window_output: dict | None = focused_output or None
    if focused is not None:
        workspace = _label(focused.get("workspace"))
        if workspace is not None:
            out_name = ws_outputs.get(str(workspace))
            if not out_name:
                for out in outputs:
                    out_ws = _label(out.get("workspace"))
                    if out_ws is not None and str(out_ws) == str(workspace):
                        candidate_name = _text(out.get("name"))
                        if candidate_name:
                            out_name = candidate_name
                            break
            if out_name:
                for out in outputs:
                    if out.get("name") == out_name:
                        window_output = out
                        break
            if window_output is focused_output:
                geom = _geometry(focused)
                if all(_is_num(geom.get(k)) for k in ("x", "y", "width", "height")):
                    cx = geom["x"] + geom["width"] / 2.0
                    cy = geom["y"] + geom["height"] / 2.0
                    for out in outputs:
                        if not all(_is_num(out.get(k)) for k in ("x", "y", "width", "height")):
                            continue
                        if (
                            out["x"] <= cx <= out["x"] + out["width"]
                            and out["y"] <= cy <= out["y"] + out["height"]
                        ):
                            window_output = out
                            break
        if workspace is None and window_output is not None:
            workspace = window_output.get("workspace")

    ctx: dict[str, Any] = {
        "compositor": "qwertywm",
        "source": "qwertywmctl get state",
        "screen_count": len(outputs),
        "multiple_screens": len(outputs) > 1,
        "focused_output": focused_output.get("name") if focused_output else None,
        "output": window_output,
        "window_output": window_output,
        "output_rect": _output_rect_of(window_output),
        "outputs": outputs,
    }
    if focused is not None:
        visible = focused.get("visible") is True if "visible" in focused else True
        ctx.update(
            {
                "app_id": _text(focused.get("app_id")),
                "window_title": _text(focused.get("title")),
                "window_id": _num(focused.get("id")),
                "workspace": workspace,
                "monitor": window_output.get("name") if window_output else None,
                "geometry": _geometry(focused),
                "floating": focused.get("floating") is True,
                "fullscreen": focused.get("fullscreen") is True,
                "visible": visible,
                "in_terminal": False,
            }
        )
    return ctx


def _walk_i3_sway_tree(tree: dict) -> dict:
    """Shared tolerant walker for i3/sway IPC trees."""
    outputs: list[dict] = []
    candidates: list[dict] = []
    focused_workspace: Any = None

    def walk(node: Any, output: str | None, workspace: Any, depth: int = 0) -> None:
        nonlocal focused_workspace
        if not isinstance(node, dict) or depth > 512:
            return
        ntype = node.get("type")
        if ntype == "output":
            name = _text(node.get("name"))
            if name:
                output = name
            rect = _sanitize_rect(node.get("rect"))
            outputs.append(
                {
                    "name": output,
                    "x": rect.get("x"),
                    "y": rect.get("y"),
                    "width": rect.get("width"),
                    "height": rect.get("height"),
                    "workspace": None,
                    "focused": node.get("focused") is True,
                    "usable": dict(rect),
                }
            )
        if ntype == "workspace":
            workspace = _text(node.get("name"))
            if node.get("focused") is True:
                focused_workspace = workspace
        children_raw: list = []
        for key in ("nodes", "floating_nodes"):
            raw = node.get(key)
            if isinstance(raw, list):
                children_raw.extend(child for child in raw if isinstance(child, dict))
        if ntype in ("con", "floating_con") and (node.get("window") is not None or not children_raw):
            geom = _node_geometry(node)
            wid = _num(node.get("window"))
            if wid is None:
                wid = _num(node.get("id"))
            fs_raw = node.get("fullscreen_mode")
            fullscreen = fs_raw is True or (_is_num(fs_raw) and fs_raw != 0)
            candidates.append(
                {
                    "id": _num(node.get("id")),
                    "focused": node.get("focused") is True,
                    "data": {
                        "app_id": _node_app_id(node),
                        "window_title": _node_title(node),
                        "window_id": wid,
                        "workspace": workspace,
                        "monitor": output,
                        "geometry": geom,
                        "floating": ntype == "floating_con"
                        or node.get("floating") is True,
                        "fullscreen": fullscreen,
                        "visible": True,
                        "in_terminal": False,
                        "_raw": node,
                    },
                }
            )
        for child in children_raw:
            walk(child, output, workspace, depth + 1)

    walk(tree, None, None)
    focus_ids = [i for i in _as_list(tree.get("focus")) if _is_num(i)]
    selected = None
    focused_candidates = [c for c in candidates if c["focused"]]
    if focused_candidates:
        with_win = [c for c in focused_candidates if c["data"]["window_id"] is not None]
        selected = (with_win or focused_candidates)[-1]
    elif focus_ids:
        wanted = set(focus_ids)
        focused_by_focus = [c for c in candidates if c["id"] in wanted]
        if focused_by_focus:
            selected = focused_by_focus[-1]
    elif candidates:
        selected = None
    return {
        "outputs": outputs,
        "selected": selected,
        "focused_workspace": focused_workspace,
    }


def parse_i3_tree(tree: Any, outputs_payload: Any = None) -> dict | None:
    """Convert ``i3-msg -t get_tree`` (+ get_outputs) JSON to context dict."""
    if not isinstance(tree, dict) or not isinstance(tree.get("type"), str):
        return None
    walked = _walk_i3_sway_tree(tree)
    outputs = _parse_i3_outputs(outputs_payload)
    if not outputs:
        outputs = walked["outputs"]
    selected_data = walked["selected"]["data"] if walked["selected"] else None
    focused_workspace = walked["focused_workspace"]
    found: dict | None = None
    if selected_data is not None:
        found = {k: v for k, v in selected_data.items() if not k.startswith("_")}
        if found.get("workspace") is None:
            found["workspace"] = focused_workspace

    focused_output_name = None
    if found and found.get("monitor"):
        focused_output_name = found["monitor"]
    else:
        for out in outputs:
            if out.get("focused"):
                focused_output_name = out.get("name")
                break
    window_output = None
    for out in outputs:
        if out.get("name") == focused_output_name:
            out["focused"] = True
            out["workspace"] = found.get("workspace") if found else out.get("workspace")
            window_output = out
            break
    if window_output is None and outputs:
        for out in outputs:
            if out.get("active"):
                out["focused"] = True
                window_output = out
                break
        if window_output is None:
            window_output = outputs[0]
            window_output["focused"] = True
    if focused_output_name is None and window_output is not None:
        focused_output_name = window_output.get("name")
    ctx: dict[str, Any] = {
        "compositor": "i3",
        "source": "i3-msg -t get_tree",
        "screen_count": len(outputs),
        "multiple_screens": len(outputs) > 1,
        "focused_output": focused_output_name,
        "output": window_output,
        "window_output": window_output,
        "output_rect": _output_rect_of(window_output),
        "outputs": outputs,
    }
    if found:
        if not found.get("monitor") and window_output:
            found["monitor"] = window_output.get("name")
        if not found.get("workspace") and focused_workspace is not None:
            found["workspace"] = focused_workspace
        ctx.update(found)
    return ctx


def parse_sway_tree(tree: Any) -> dict | None:
    """Convert ``swaymsg -t get_tree`` JSON to the same context shape."""
    if not isinstance(tree, dict) or not isinstance(tree.get("type"), str):
        return None
    walked = _walk_i3_sway_tree(tree)
    outputs = walked["outputs"]
    selected_data = walked["selected"]["data"] if walked["selected"] else None
    found: dict | None = None
    if selected_data is not None:
        found = {k: v for k, v in selected_data.items() if not k.startswith("_")}
        if found.get("workspace") is None:
            found["workspace"] = walked["focused_workspace"]
    focused_workspace = walked["focused_workspace"]
    for out in outputs:
        if out.get("focused"):
            out["workspace"] = focused_workspace
    focused_output = next((o for o in outputs if o.get("focused")), None)
    if focused_output is None and outputs:
        focused_output = outputs[0]
        focused_output["focused"] = True
    if found and found.get("monitor"):
        for out in outputs:
            if out.get("name") == found["monitor"]:
                out["focused"] = True
                if focused_output is not None and focused_output is not out:
                    focused_output["focused"] = False
                focused_output = out
                break
    ctx: dict[str, Any] = {
        "compositor": "sway",
        "source": "swaymsg -t get_tree",
        "screen_count": len(outputs),
        "multiple_screens": len(outputs) > 1,
        "focused_output": focused_output.get("name") if focused_output else None,
        "output": focused_output,
        "window_output": focused_output,
        "output_rect": _output_rect_of(focused_output),
        "outputs": outputs,
    }
    if found:
        if focused_output and not found.get("monitor"):
            found["monitor"] = focused_output.get("name")
        if focused_output and not found.get("workspace"):
            found["workspace"] = focused_output.get("workspace")
        ctx.update(found)
    return ctx

def _run_json(cmd: list[str], timeout: float) -> tuple[Any | None, str | None]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=_cmd_timeout(timeout),
            check=False,
        )
    except FileNotFoundError:
        return None, f"{cmd[0]} no encontrado"
    except subprocess.TimeoutExpired:
        return None, f"{cmd[0]} timeout ({timeout}s)"
    except Exception as exc:  # noqa: BLE001
        return None, f"{cmd[0]} error: {type(exc).__name__}"
    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode("utf-8", "replace").strip()
        return None, f"{cmd[0]} rc={proc.returncode}: {err[:160]}"
    try:
        return json.loads(proc.stdout.decode("utf-8", "replace")), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{cmd[0]} JSON inválido: {type(exc).__name__}"


def _cul_context(timeout: float) -> tuple[dict | None, str | None]:
    """Best-effort fallback via CUL MCP focused_window (wlr-foreign-toplevel)."""
    try:
        from .executor import CulExecutor, find_cul_binary
    except Exception as exc:  # noqa: BLE001
        return None, f"CUL import error: {type(exc).__name__}"
    try:
        binary = find_cul_binary()
    except Exception as exc:  # noqa: BLE001
        return None, f"CUL binary lookup error: {type(exc).__name__}"
    if not binary:
        return None, "computer-use-linux no encontrado"
    try:
        with CulExecutor(binary=binary, timeout=max(2.0, timeout)) as cul:
            payload = cul.call_tool("focused_window", {}, timeout=max(2.0, timeout))
    except Exception as exc:  # noqa: BLE001
        return None, f"CUL focused_window error: {type(exc).__name__}"
    if not isinstance(payload, dict) or payload.get("ok") is False:
        return None, "CUL focused_window falló"
    inner = payload.get("result")
    if not isinstance(inner, dict):
        return None, "CUL focused_window sin result"
    win = inner.get("focused_window")
    if not isinstance(win, dict):
        return None, "CUL focused_window vacío"
    bounds_raw = win.get("bounds")
    geometry = _sanitize_rect(bounds_raw) if isinstance(bounds_raw, dict) else None
    if geometry == {}:
        geometry = None
    ctx: dict[str, Any] = {
        "compositor": detect_compositor_name(),
        "source": "computer-use-linux focused_window",
        "app_id": _text(win.get("app_id")) or _text(win.get("wm_class")),
        "window_title": _text(win.get("title")),
        "window_id": _num(win.get("window_id")),
        "workspace": _label(win.get("workspace")),
        "monitor": None,
        "geometry": geometry,
        "in_terminal": False,
        "screen_count": None,
        "multiple_screens": None,
        "output": None,
    }
    return ctx, None


def probe(timeout: float = 1.0, *, use_cul: bool = True) -> dict:
    """Probe available window-context sources.

    Returns dict with ``compositor``, ``source``, ``available``, ``context``,
    ``errors`` and binary presence flags. Never raises.
    """
    info: dict[str, Any] = {
        "compositor": "desconocido",
        "source": None,
        "available": False,
        "context": {},
        "errors": [],
        "qwertywmctl_present": False,
        "i3msg_present": False,
        "swaymsg_present": False,
    }
    try:
        info["qwertywmctl_present"] = bool(shutil.which(QVERTYWMCONTROL))
        info["i3msg_present"] = bool(shutil.which(I3MSG))
        info["swaymsg_present"] = bool(shutil.which(SWAYMSG))
    except Exception as exc:  # noqa: BLE001
        info["errors"].append(f"búsqueda de binarios error: {type(exc).__name__}")

    if info["qwertywmctl_present"]:
        state, err = _run_json([QVERTYWMCONTROL, "get", "state"], timeout)
        if err:
            info["errors"].append(err)
        ctx = None
        if state is not None:
            try:
                ctx = parse_qwertywm_state(state)
            except Exception as exc:  # noqa: BLE001
                info["errors"].append(f"qwertywmctl get state JSON inválido: {type(exc).__name__}")
                ctx = None
        if ctx is not None:
            info.update(
                {
                    "compositor": "qwertywm",
                    "source": "qwertywmctl get state",
                    "available": True,
                    "context": ctx,
                }
            )
            return info
        if state is not None and ctx is None:
            info["errors"].append("qwertywmctl get state JSON sin windows/focused_window")
    else:
        info["errors"].append("qwertywmctl no encontrado")

    if info["i3msg_present"]:
        tree, err = _run_json([I3MSG, "-t", "get_tree"], timeout)
        if err:
            info["errors"].append(err)
        ctx = None
        if tree is not None:
            outputs_payload = None
            out_err = None
            try:
                outputs_payload, out_err = _run_json([I3MSG, "-t", "get_outputs"], timeout)
            except Exception as exc:  # noqa: BLE001
                out_err = str(type(exc).__name__)
            if out_err:
                info["errors"].append(out_err)
            try:
                ctx = parse_i3_tree(tree, outputs_payload)
            except Exception as exc:  # noqa: BLE001
                info["errors"].append(f"i3-msg get_tree JSON inválido: {type(exc).__name__}")
                ctx = None
        if ctx is not None:
            info.update(
                {
                    "compositor": "i3",
                    "source": "i3-msg -t get_tree",
                    "available": True,
                    "context": ctx,
                }
            )
            return info
    else:
        info["errors"].append("i3-msg no encontrado")

    if info["swaymsg_present"]:
        tree, err = _run_json([SWAYMSG, "-t", "get_tree"], timeout)
        if err:
            info["errors"].append(err)
        ctx = None
        if tree is not None:
            try:
                ctx = parse_sway_tree(tree)
            except Exception as exc:  # noqa: BLE001
                info["errors"].append(f"swaymsg get_tree JSON inválido: {type(exc).__name__}")
                ctx = None
        if ctx is not None:
            info.update(
                {
                    "compositor": "sway",
                    "source": "swaymsg -t get_tree",
                    "available": True,
                    "context": ctx,
                }
            )
            return info
    else:
        info["errors"].append("swaymsg no encontrado")

    if use_cul:
        try:
            ctx, err = _cul_context(timeout)
        except Exception as exc:  # noqa: BLE001
            ctx, err = None, f"CUL error: {type(exc).__name__}"
        if err:
            info["errors"].append(err)
        if ctx is not None:
            info.update(
                {
                    "compositor": ctx.get("compositor") or detect_compositor_name(),
                    "source": ctx.get("source"),
                    "available": True,
                    "context": ctx,
                }
            )
            return info

    try:
        info["compositor"] = detect_compositor_name()
    except Exception:
        info["compositor"] = "desconocido"
    if not info["errors"]:
        info["errors"].append("sin fuente de contexto de ventana disponible")
    return info


def shortcut_hints(compositor: str | None = None) -> dict:
    """Real desktop/launcher shortcut hints for the prompt (config-aware)."""
    comp = str(compositor or detect_compositor_name()).strip().lower()
    if comp in ("qwertywm", "river"):
        return {
            "compositor": comp,
            "workspaces_primary": "escritorios 1..10: Super+1..Super+9 y Super+0 (Super+1 = escritorio 1)",
            "workspaces_secondary": "en DP-3 (escritorios 11..20): Alt+1..Alt+9 y Alt+0",
            "launcher": "Super+Shift+Return (wmenu-run)",
            "tip": "Para cambiar de escritorio usá press_key (ej. Super+1). Para abrir apps usá open_app.",
        }
    if comp == "sway":
        return {
            "compositor": "sway",
            "workspaces_primary": "$mod+N (normalmente Super+1..Super+9; configurable)",
            "launcher": "$mod+d o $mod+Shift+Return según config (usar open_app si no se conoce)",
            "tip": "No emitas modificadores solos; usá open_app para abrir aplicaciones.",
        }
    if comp == "i3":
        return {
            "compositor": "i3",
            "workspaces_primary": "$mod+N (normalmente Super+1..Super+9; configurable)",
            "launcher": "$mod+d o $mod+Return según config (usar open_app si no se conoce)",
            "tip": "No emitas modificadores solos; usá open_app para abrir aplicaciones.",
        }
    return {
        "compositor": comp or "desconocido",
        "workspaces_primary": "$mod+N (genérico; usar open_app para apps)",
        "launcher": "desconocido; usar open_app para abrir aplicaciones",
        "tip": "No emitas modificadores solos; usá open_app para abrir aplicaciones.",
    }


def window_context(timeout: float = 1.0) -> dict:
    """Return focused-window/output context from the best available source."""
    try:
        info = probe(timeout)
        return info.get("context") or {}
    except Exception:
        return {}


__all__ = [
    "detect_compositor_name",
    "parse_i3_tree",
    "parse_qwertywm_state",
    "parse_sway_tree",
    "probe",
    "shortcut_hints",
    "window_context",
]

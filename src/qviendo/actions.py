"""Strict action contract validation for qviendo (protocol 1, §7 of the plan).

The model proposes JSON; this module rejects unknown fields/types/ranges rather
than guessing. No execution happens here.
"""
from __future__ import annotations

import math
import re
from typing import Any

PROTOCOL = 1
MAX_ACTIONS_PER_TURN = 3
DEFAULT_FRAME_WIDTH = 1280
DEFAULT_FRAME_HEIGHT = 720


class ActionValidationError(ValueError):
    """Raised when an action envelope does not satisfy protocol 1."""

    def __init__(self, errors: list[str] | str) -> None:
        if isinstance(errors, str):
            errors = [errors]
        self.errors = errors
        super().__init__("; ".join(errors))


ACTION_TYPES = {
    "click",
    "double_click",
    "right_click",
    "drag",
    "scroll",
    "type_text",
    "press_key",
    "wait",
    "annotate",
    "open_app",
    "ask_confirm",
    "done",
}

_BUTTONS = {"left", "right", "middle"}
_DIRECTIONS = {"up", "down", "left", "right"}
_SHAPES = {"circle", "arrow", "text"}
_MODIFIERS = {
    "ctrl",
    "control",
    "alt",
    "option",
    "shift",
    "meta",
    "super",
    "cmd",
    "command",
    "mod4",
}
_NAMED_KEYS = {
    "enter",
    "return",
    "kp_enter",
    "escape",
    "esc",
    "tab",
    "backspace",
    "delete",
    "del",
    "space",
    "home",
    "end",
    "pageup",
    "pagedown",
    "up",
    "down",
    "left",
    "right",
    "arrowup",
    "arrowdown",
    "arrowleft",
    "arrowright",
    "insert",
    "print",
    "pause",
    "menu",
    "capslock",
    "numlock",
    "scrolllock",
    "minus",
    "equal",
    "bracketleft",
    "bracketright",
    "backslash",
    "semicolon",
    "apostrophe",
    "grave",
    "comma",
    "period",
    "slash",
}
_KEY_TOKEN_RE = re.compile(r"^[A-Za-z0-9_+.-]+$")

# Canonical aliases shared by validation and policy. All tokens are lowercased
# before lookup; policy always evaluates the normalized chord.
KEY_TOKEN_ALIASES = {
    "control": "ctrl",
    "return": "enter",
    "kp_enter": "enter",
    "kpentero": "enter",
    "esc": "escape",
    "del": "delete",
    "option": "alt",
    "cmd": "super",
    "command": "super",
    "meta": "super",
    "mod4": "super",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
}
_CANONICAL_MODIFIERS = {"ctrl", "alt", "shift", "super"}
_CANONICAL_NAMED_KEYS = _NAMED_KEYS - {"return", "esc", "del"} | {"enter", "escape", "delete"}


def normalize_key_token(token: str) -> str:
    low = token.strip().lower()
    return KEY_TOKEN_ALIASES.get(low, low)


def normalize_key_chord(keys: str) -> str:
    """Normalize a key chord (e.g. KP_Enter -> enter, Control+W -> ctrl+w)."""
    parts = [normalize_key_token(p) for p in str(keys).split("+") if p.strip()]
    return "+".join(parts)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_keys(obj: dict, allowed: set[str], where: str, errors: list[str]) -> bool:
    extra = sorted(set(obj) - allowed)
    if extra:
        errors.append(f"{where}: unknown field(s): {', '.join(extra)}")
        return False
    return True


def _coord(value: Any, limit: int, name: str, where: str, errors: list[str]) -> bool:
    if not _is_number(value):
        errors.append(f"{where}.{name}: must be a number")
        return False
    if value < 0 or value > limit:
        errors.append(f"{where}.{name}: out of range 0..{limit}")
        return False
    return True


def _point(value: Any, width: int, height: int, where: str, errors: list[str]) -> bool:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        errors.append(f"{where}: must be [x, y]")
        return False
    ok = _coord(value[0], width, "x", where, errors)
    ok = _coord(value[1], height, "y", where, errors) and ok
    return ok


def _text_controls_ok(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if ch in ("\n", "\t"):
            continue
        if code == 0 or code == 127 or (0 <= code < 0x20) or (0x7F <= code <= 0x9F):
            return False
    return True


def _validate_press_key(keys: str, where: str, errors: list[str]) -> bool:
    if not isinstance(keys, str) or not keys.strip():
        errors.append(f"{where}.keys: must be a non-empty string")
        return False
    if len(keys) > 64:
        errors.append(f"{where}.keys: too long")
        return False
    tokens = keys.split("+")
    if any(not t for t in tokens):
        errors.append(f"{where}.keys: empty token in chord")
        return False
    for tok in tokens:
        raw = tok.strip()
        if not raw or not _KEY_TOKEN_RE.match(raw):
            errors.append(f"{where}.keys: invalid token {tok!r}")
            return False
        norm = normalize_key_token(raw)
        if norm in _CANONICAL_MODIFIERS or norm in _CANONICAL_NAMED_KEYS:
            continue
        if len(norm) == 1 and norm.isalnum():
            continue
        if re.fullmatch(r"f([1-9]|1[0-2])", norm):
            continue
        errors.append(f"{where}.keys: key {tok!r} not in whitelist")
        return False
    return True


def open_app_name_error(name: Any) -> str | None:
    """Validate open_app name (1..100, no controls, paths, flags or shell)."""
    if not isinstance(name, str):
        return "name: must be a string"
    if not name or len(name) > 100:
        return "name: must be 1..100 chars"
    if name != name.strip():
        return "name: must not have leading/trailing whitespace"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        return "name: contains control characters"
    if name.startswith("-"):
        return "name: must not start with '-'"
    if "/" in name or "\\" in name:
        return "name: paths are not allowed"
    if any(ch in name for ch in ";|&$`<>"):
        return "name: shell metacharacters are not allowed"
    return None


def _validate_single(action: Any, width: int, height: int, where: str, errors: list[str]) -> None:
    if not isinstance(action, dict):
        errors.append(f"{where}: action must be an object")
        return
    atype = action.get("type")
    if not isinstance(atype, str) or atype not in ACTION_TYPES:
        errors.append(f"{where}.type: unknown action type {atype!r}")
        return
    start = len(errors)

    if atype in ("click", "double_click", "right_click"):
        # CUL click does not accept modifiers; reject instead of ignoring them.
        allowed = {"type", "x", "y"}
        if atype != "right_click":
            allowed.add("button")
        _check_keys(action, allowed, where, errors)
        if "modifiers" in action:
            errors.append(f"{where}.modifiers: not supported by CUL click")
        if "x" not in action or "y" not in action:
            errors.append(f"{where}: x and y are required")
        else:
            _coord(action["x"], width, "x", where, errors)
            _coord(action["y"], height, "y", where, errors)
        if "button" in action and action["button"] not in _BUTTONS:
            errors.append(f"{where}.button: must be left|right|middle")

    elif atype == "drag":
        # CUL drag only has left button and no duration_ms; reject unsupported fields.
        allowed = {"type", "from", "to", "button"}
        _check_keys(action, allowed, where, errors)
        if "duration_ms" in action:
            errors.append(f"{where}.duration_ms: not supported by CUL drag")
        if "from" not in action or "to" not in action:
            errors.append(f"{where}: from and to are required")
        else:
            _point(action["from"], width, height, f"{where}.from", errors)
            _point(action["to"], width, height, f"{where}.to", errors)
        if "button" in action and action["button"] != "left":
            errors.append(f"{where}.button: CUL drag only supports left button")

    elif atype == "scroll":
        allowed = {"type", "x", "y", "direction", "amount"}
        _check_keys(action, allowed, where, errors)
        if "x" not in action or "y" not in action:
            errors.append(f"{where}: x and y are required")
        else:
            _coord(action["x"], width, "x", where, errors)
            _coord(action["y"], height, "y", where, errors)
        if action.get("direction") not in _DIRECTIONS:
            errors.append(f"{where}.direction: must be up|down|left|right")
        amount = action.get("amount")
        if not _is_int(amount) or not (1 <= amount <= 20):
            errors.append(f"{where}.amount: must be integer 1..20")

    elif atype == "type_text":
        _check_keys(action, {"type", "text"}, where, errors)
        text = action.get("text")
        if not isinstance(text, str):
            errors.append(f"{where}.text: must be a string")
        else:
            if len(text) > 2000:
                errors.append(f"{where}.text: max 2000 chars")
            if not _text_controls_ok(text):
                errors.append(f"{where}.text: contains disallowed control characters")

    elif atype == "press_key":
        _check_keys(action, {"type", "keys", "target"}, where, errors)
        _validate_press_key(action.get("keys"), where, errors)
        if "target" in action:
            t = action["target"]
            if not isinstance(t, str) or len(t) > 200:
                errors.append(f"{where}.target: must be string <=200 chars")

    elif atype == "wait":
        _check_keys(action, {"type", "ms"}, where, errors)
        ms = action.get("ms")
        if not _is_int(ms) or not (50 <= ms <= 5000):
            errors.append(f"{where}.ms: must be integer 50..5000")

    elif atype == "annotate":
        _check_keys(action, {"type", "shape", "x", "y", "r", "to", "label", "ttl_ms"}, where, errors)
        if action.get("shape") not in _SHAPES:
            errors.append(f"{where}.shape: must be circle|arrow|text")
        if "x" not in action or "y" not in action:
            errors.append(f"{where}: x and y are required")
        else:
            _coord(action["x"], width, "x", where, errors)
            _coord(action["y"], height, "y", where, errors)
        if "r" in action:
            r = action["r"]
            if not _is_number(r) or not (1 <= r <= 1000):
                errors.append(f"{where}.r: must be number 1..1000")
        if "to" in action:
            _point(action["to"], width, height, f"{where}.to", errors)
        if "label" in action:
            lab = action["label"]
            if not isinstance(lab, str) or len(lab) > 80:
                errors.append(f"{where}.label: must be string <=80 chars")
        if "ttl_ms" in action:
            ttl = action["ttl_ms"]
            if not _is_int(ttl) or not (100 <= ttl <= 30000):
                errors.append(f"{where}.ttl_ms: must be integer 100..30000")

    elif atype == "open_app":
        _check_keys(action, {"type", "name"}, where, errors)
        err = open_app_name_error(action.get("name"))
        if err:
            errors.append(f"{where}.{err}")

    elif atype == "ask_confirm":
        _check_keys(action, {"type", "question", "reason", "proposed"}, where, errors)
        for field in ("question", "reason"):
            v = action.get(field)
            if not isinstance(v, str) or not v.strip() or len(v) > 1000:
                errors.append(f"{where}.{field}: must be non-empty string <=1000 chars")
        proposed = action.get("proposed")
        if not isinstance(proposed, dict):
            errors.append(f"{where}.proposed: must be an action object")
        else:
            ptype = proposed.get("type")
            if ptype in ("ask_confirm", "done", "annotate"):
                errors.append(f"{where}.proposed: type {ptype!r} not allowed as proposed action")
            else:
                _validate_single(proposed, width, height, f"{where}.proposed", errors)

    elif atype == "done":
        _check_keys(action, {"type", "summary", "ok"}, where, errors)
        summary = action.get("summary")
        if not isinstance(summary, str) or len(summary) > 1000:
            errors.append(f"{where}.summary: must be string <=1000 chars")
        ok = action.get("ok")
        if not isinstance(ok, bool):
            errors.append(f"{where}.ok: must be boolean")

    del start  # errors list is shared; caller checks growth


def validate_action(
    action: Any,
    frame_width: int = DEFAULT_FRAME_WIDTH,
    frame_height: int = DEFAULT_FRAME_HEIGHT,
) -> dict:
    """Validate one action and return a normalized copy (defaults filled)."""
    errors: list[str] = []
    _validate_single(action, frame_width, frame_height, "action", errors)
    if errors:
        raise ActionValidationError(errors)
    out = dict(action)
    if out["type"] == "click":
        out.setdefault("button", "left")
    elif out["type"] in ("double_click", "right_click"):
        if out["type"] == "right_click":
            out["button"] = "right"
        else:
            out.setdefault("button", "left")
    elif out["type"] == "drag":
        out.setdefault("button", "left")
    elif out["type"] == "annotate":
        out.setdefault("ttl_ms", 1500)
    return out


def validate_envelope(
    obj: Any,
    frame_width: int = DEFAULT_FRAME_WIDTH,
    frame_height: int = DEFAULT_FRAME_HEIGHT,
) -> dict:
    """Validate the full protocol-1 JSON envelope and return a normalized copy."""
    errors: list[str] = []
    if not isinstance(obj, dict):
        raise ActionValidationError("envelope must be a JSON object")
    _check_keys(obj, {"protocol", "say", "heard_text", "actions"}, "envelope", errors)
    if obj.get("protocol") != PROTOCOL:
        errors.append(f"protocol: must be {PROTOCOL}")
    say = obj.get("say")
    if not isinstance(say, str) or len(say) > 2000:
        errors.append("say: must be string <=2000 chars")
    heard = obj.get("heard_text")
    if heard is not None and (not isinstance(heard, str) or len(heard) > 2000):
        errors.append("heard_text: must be null or string <=2000 chars")
    actions = obj.get("actions")
    if not isinstance(actions, list) or not (1 <= len(actions) <= MAX_ACTIONS_PER_TURN):
        errors.append(f"actions: must be a list of 1..{MAX_ACTIONS_PER_TURN} actions")
        raise ActionValidationError(errors)

    normalized: list[dict] = []
    for idx, act in enumerate(actions):
        _validate_single(act, frame_width, frame_height, f"actions[{idx}]", errors)
    types = [a.get("type") for a in actions if isinstance(a, dict)]
    if any(t in ("ask_confirm", "done") for t in types):
        if len(actions) != 1:
            errors.append("actions: ask_confirm/done must be the only action of the turn")
    if errors:
        raise ActionValidationError(errors)
    for idx, act in enumerate(actions):
        normalized.append(
            validate_action(act, frame_width=frame_width, frame_height=frame_height)
        )
    out = {
        "protocol": PROTOCOL,
        "say": say,
        "heard_text": heard,
        "actions": normalized,
    }
    return out

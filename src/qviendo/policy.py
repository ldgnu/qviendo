"""Policy engine (v0 basic §8): allow / confirm / deny.

The model's own risk label is never trusted; decisions are computed from the
action and trusted local context (focused window/app/field metadata).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .actions import normalize_key_chord, open_app_name_error

LEVELS = ("allow", "confirm", "deny")
_RANK = {level: i for i, level in enumerate(LEVELS)}

# Apps where any synthetic input is denied by default (password managers, wallets, banking).
DEFAULT_DENYLIST_APPS = {
    "keepassxc",
    "keepass",
    "bitwarden",
    "1password",
    "onepassword",
    "protonpass",
    "enpass",
    "seahorse",
    "passwords",
    "gnome-passwords",
    "electrum",
    "exodus",
    "metamask",
    "phantom",
    "banking",
    "homebank",
}

_SENSITIVE_RE = re.compile(
    r"(enviar|send|publicar|post|compartir|share|responder|reply|twittear|submit|"
    r"borrar|eliminar|delete|remove|formatear|vaciar|sobrescribir|reemplazar|"
    r"descartar|discard|pagar|pay|comprar|buy|suscribir|transferir|aceptar|allow|"
    r"grant|autorizar|instalar|ejecutar|run|guardar\s+cambios|"
    r"cerrar\s+sin\s+guardar|salir\s+sin\s+guardar|descartar\s+cambios|"
    r"no\s+guardar|sin\s+guardar|close\s+without\s+saving|discard\s+changes)",
    re.IGNORECASE,
)

_DESTRUCTIVE_KEYS = {"delete", "del", "alt+f4", "ctrl+w", "ctrl+q"}


@dataclass
class Decision:
    level: str
    reasons: list[str] = field(default_factory=list)
    action_type: str | None = None

    def __post_init__(self) -> None:
        if self.level not in LEVELS:
            raise ValueError(f"invalid policy level: {self.level}")

    @property
    def allow(self) -> bool:
        return self.level == "allow"

    @property
    def needs_confirm(self) -> bool:
        return self.level == "confirm"

    @property
    def denied(self) -> bool:
        return self.level == "deny"

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "reasons": list(self.reasons),
            "action_type": self.action_type,
        }


def _worst(decisions: list[Decision], action_type: str | None = None) -> Decision:
    if not decisions:
        return Decision("allow", ["no action"], action_type)
    worst = max(decisions, key=lambda d: _RANK[d.level])
    reasons: list[str] = []
    for d in decisions:
        for r in d.reasons:
            if r not in reasons:
                reasons.append(r)
    return Decision(worst.level, reasons, action_type)


def _ctx_values(ctx: dict) -> str:
    parts: list[str] = []
    for key in ("window_title", "target_name", "target_label", "button_label", "text"):
        v = ctx.get(key)
        if isinstance(v, str) and v:
            parts.append(v)
    return " ".join(parts)


def _is_password_field(ctx: dict) -> bool:
    if ctx.get("is_password") or ctx.get("password_field"):
        return True
    for key in ("field_role", "target_role", "role"):
        v = ctx.get(key)
        if isinstance(v, str) and v.strip().lower() in {"password", "passwd", "secret", "passwordtext"}:
            return True
    return False


def _normalize_app_id(value: str) -> str:
    """Normalize app IDs: lower + only alphanumerics (dots/dashes stripped)."""
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _is_denied_app(ctx: dict) -> bool:
    app = ctx.get("app_id") or ctx.get("app") or ""
    if not isinstance(app, str):
        return False
    app_norm = _normalize_app_id(app)
    if not app_norm:
        return False
    denylist = ctx.get("denylist_apps") or DEFAULT_DENYLIST_APPS
    for item in denylist:
        it_norm = _normalize_app_id(str(item))
        if it_norm and (app_norm == it_norm or it_norm in app_norm):
            return True
    return False


def _is_terminal(ctx: dict) -> bool:
    if ctx.get("in_terminal") or ctx.get("is_terminal"):
        return True
    app = (ctx.get("app_id") or ctx.get("app") or "").lower()
    if any(x in app for x in ("terminal", "alacritty", "kitty", "foot", "wezterm", "konsole", "xterm")):
        return True
    title = (ctx.get("window_title") or "").lower()
    return any(x in title for x in (" - bash", " - zsh", " - fish", "/bin/sh", "terminal"))


def _normalize_key(key: str) -> str:
    return normalize_key_chord(key)


def decide(action: dict, context: dict | None = None) -> Decision:
    """Classify one action as allow / confirm / deny."""
    ctx = context or {}
    atype = action.get("type")
    reasons: list[str] = []

    if _is_denied_app(ctx):
        return Decision("deny", ["app in denylist (sensitive)"], atype)

    if atype in ("wait", "annotate", "done"):
        return Decision("allow", [], atype)

    if atype == "open_app":
        if open_app_name_error(action.get("name")):
            return Decision("deny", ["invalid open_app name"], atype)
        return Decision("allow", [], atype)

    if atype == "ask_confirm":
        return Decision("confirm", ["model requested confirmation"], atype)

    if atype == "type_text":
        text = action.get("text", "")
        if _is_password_field(ctx):
            return Decision("deny", ["type_text into password field is forbidden"], atype)
        if not isinstance(text, str):
            return Decision("deny", ["invalid text"], atype)
        if "\n" in text or len(text) > 500:
            reasons.append("type_text with newline or >500 chars")
        if _is_terminal(ctx) and re.search(r"(^|\s)(rm|sudo|curl|wget|chmod|chown|dd)\b|>|<<|\|", text):
            reasons.append("potentially destructive/network terminal command")
        if reasons:
            return Decision("confirm", reasons, atype)
        return Decision("allow", [], atype)

    if atype == "press_key":
        keys = _normalize_key(str(action.get("keys", "")))
        tokens = keys.split("+")
        if "delete" in tokens or keys in _DESTRUCTIVE_KEYS:
            reasons.append(f"destructive key chord {keys}")
        if tokens and tokens[-1] in ("enter",):
            focused_msg = bool(ctx.get("focused_message_field") or ctx.get("is_message_field"))
            prev = ctx.get("prev_action_type")
            same_window = True
            if "prev_action_window" in ctx and "window_id" in ctx:
                same_window = ctx.get("prev_action_window") == ctx.get("window_id")
            if _is_terminal(ctx) or focused_msg or (prev == "type_text" and same_window):
                reasons.append(f"Enter key in sensitive context ({keys})")
        if reasons:
            return Decision("confirm", reasons, atype)
        return Decision("allow", [], atype)

    if atype in ("click", "double_click", "right_click"):
        haystack = _ctx_values(ctx)
        if _SENSITIVE_RE.search(haystack):
            reasons.append("target keyword is sensitive (send/delete/pay/etc.)")
        if reasons:
            return Decision("confirm", reasons, atype)
        return Decision("allow", [], atype)

    if atype == "drag":
        haystack = _ctx_values(ctx)
        drop_target = ctx.get("drop_target") or ""
        if _SENSITIVE_RE.search(haystack) or _SENSITIVE_RE.search(str(drop_target)):
            reasons.append("drag to/from sensitive target")
        if reasons:
            return Decision("confirm", reasons, atype)
        return Decision("allow", [], atype)

    if atype == "scroll":
        return Decision("allow", [], atype)

    return Decision("deny", [f"unknown action type: {atype!r}"], atype)


def decide_envelope(envelope: dict, context: dict | None = None) -> Decision:
    """Classify all actions in a protocol-1 envelope (worst level wins)."""
    ctx = dict(context or {})
    actions = envelope.get("actions") or []
    decisions: list[Decision] = []
    prev_type: str | None = ctx.get("prev_action_type")
    for act in actions:
        local_ctx = dict(ctx)
        if prev_type is not None:
            # Always update: the previous action *inside this turn* must not be
            # shadowed by a stale context value (e.g. [type_text, Return] with
            # ctx.prev_action_type="click" must still confirm Return).
            local_ctx["prev_action_type"] = prev_type
        else:
            local_ctx.pop("prev_action_type", None)
        if isinstance(act, dict):
            d = decide(act, local_ctx)
            decisions.append(d)
            prev_type = act.get("type")
    result = _worst(decisions)
    if actions and isinstance(actions[-1], dict):
        result.action_type = actions[-1].get("type")
    return result


__all__ = [
    "Decision",
    "Decide",
    "decide",
    "decide_envelope",
    "DEFAULT_DENYLIST_APPS",
    "LEVELS",
]
Decide = Decision

"""Hex-inspired dark theme (palette + GTK4 CSS) for the qviendo overlay.

Reference: Hex 3.5.2 Settings window. Palette is exact:
bg #161616, deep #080808, hover/selection #2e2e2e, borders #282828,
normal button #242424, text #fafafa/#b7b7b7/#808080, accent green #6bd586.
Alert/deny uses a discreet #d97772 (no red in Hex settings).
"""
from __future__ import annotations

HEX_BG = "#161616"
HEX_DEEP = "#080808"
HEX_HOVER = "#2e2e2e"
HEX_BORDER = "#282828"
HEX_BUTTON = "#242424"
HEX_TEXT = "#fafafa"
HEX_TEXT_SECONDARY = "#b7b7b7"
HEX_MUTED = "#808080"
HEX_ACCENT = "#6bd586"
HEX_ALERT = "#d97772"
HEX_ON_ACCENT = "#0b0b0b"
HEX_RADIUS = 12
HEX_FONT = 'Inter, Cantarell, "DejaVu Sans", sans-serif'

HEX_PALETTE = {
    "bg": HEX_BG,
    "deep": HEX_DEEP,
    "hover": HEX_HOVER,
    "border": HEX_BORDER,
    "button": HEX_BUTTON,
    "text": HEX_TEXT,
    "secondary": HEX_TEXT_SECONDARY,
    "muted": HEX_MUTED,
    "accent": HEX_ACCENT,
    "alert": HEX_ALERT,
    "on_accent": HEX_ON_ACCENT,
}

HEX_CSS = f"""
/* qviendo Hex theme — windows transparent for rounded layer-shell cards */
* {{
  font-family: {HEX_FONT};
}}
window, window.hex-window {{
  background-color: transparent;
  background-image: none;
  color: {HEX_TEXT};
  box-shadow: none;
  border: none;
}}
label {{
  color: {HEX_TEXT};
  text-shadow: none;
}}
.dim-label, label.dim-label {{
  color: {HEX_TEXT_SECONDARY};
  opacity: 1;
}}
.warning {{
  color: {HEX_TEXT_SECONDARY};
}}
.hex-banner {{
  background-color: {HEX_BUTTON};
  color: {HEX_TEXT_SECONDARY};
  border: 1px solid {HEX_BORDER};
  border-radius: 8px;
  padding: 4px 8px;
  font-size: 11px;
}}
.hex-card {{
  background-color: {HEX_BG};
  border: 1px solid {HEX_BORDER};
  border-radius: {HEX_RADIUS}px;
  padding: 14px;
  box-shadow: none;
}}
.hex-hud {{
  background-color: {HEX_BG};
  border-radius: 12px;
  padding: 11px 14px;
}}
.hex-panel {{
  background-color: {HEX_BG};
  border-radius: 12px;
  padding: 16px;
}}
.hex-modal {{
  background-color: {HEX_BG};
  border: 1px solid {HEX_BORDER};
  border-radius: 12px;
  padding: 20px;
}}
.hex-title {{
  font-size: 14px;
  font-weight: 600;
  color: {HEX_TEXT};
}}
.hex-subtitle {{
  font-size: 13px;
  color: {HEX_TEXT_SECONDARY};
}}
.hex-muted {{
  font-size: 12px;
  color: {HEX_MUTED};
}}
.hex-secondary {{
  font-size: 12px;
  color: {HEX_TEXT_SECONDARY};
}}
.hex-chip {{
  background-color: {HEX_BUTTON};
  color: {HEX_TEXT_SECONDARY};
  border: 1px solid {HEX_BORDER};
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
}}
.hex-notice {{
  background-color: {HEX_BUTTON};
  color: {HEX_TEXT_SECONDARY};
  border: 1px solid {HEX_BORDER};
  border-radius: 8px;
  padding: 8px 10px;
  font-size: 12px;
}}
.hex-notice-paused {{
  border-color: {HEX_ACCENT};
}}
.hex-dot {{
  color: {HEX_MUTED};
  font-size: 14px;
}}
.hex-dot-active {{
  color: {HEX_ACCENT};
}}
.hex-dot-idle {{
  color: {HEX_MUTED};
}}
.hex-dot-paused {{
  color: {HEX_TEXT_SECONDARY};
}}
.hex-dot-error {{
  color: {HEX_ALERT};
}}
entry, entry.hex-entry {{
  background-color: {HEX_DEEP};
  background-image: none;
  color: {HEX_TEXT};
  border: 1px solid {HEX_BORDER};
  border-radius: 10px;
  padding: 10px 12px;
  min-height: 26px;
  box-shadow: none;
  caret-color: {HEX_ACCENT};
  outline: none;
}}
entry.hex-entry:focus, entry.hex-entry:focus-within {{
  border-color: {HEX_ACCENT};
}}
entry.hex-entry text {{
  background-color: transparent;
  color: {HEX_TEXT};
}}
entry.hex-entry text > placeholder {{
  color: {HEX_MUTED};
}}
button, button.hex-button {{
  background-image: none;
  background-color: {HEX_BUTTON};
  color: {HEX_TEXT};
  border: 1px solid {HEX_BORDER};
  border-radius: 10px;
  padding: 8px 14px;
  min-height: 0;
  box-shadow: none;
  text-shadow: none;
  font-size: 13px;
  font-weight: 500;
  outline: none;
}}
button:hover, button.hex-button:hover {{
  background-color: {HEX_HOVER};
  color: {HEX_TEXT};
}}
button:active, button.hex-button:active {{
  background-color: {HEX_HOVER};
}}
button:focus, button.hex-button:focus {{
  border-color: {HEX_ACCENT};
  outline: none;
}}
button.hex-chip-button {{
  border-radius: 999px;
  padding: 7px 14px;
  color: {HEX_TEXT_SECONDARY};
  background-color: {HEX_BUTTON};
  border: 1px solid {HEX_BORDER};
}}
button.hex-chip-button:hover {{
  background-color: {HEX_HOVER};
  color: {HEX_TEXT};
}}
button.hex-stop {{
  background-color: {HEX_BUTTON};
  color: {HEX_TEXT};
  border-color: {HEX_BORDER};
}}
button.hex-approve {{
  background-color: {HEX_ACCENT};
  color: {HEX_ON_ACCENT};
  border-color: {HEX_ACCENT};
  font-weight: 600;
}}
button.hex-approve:hover {{
  background-color: #7fe09a;
  color: {HEX_ON_ACCENT};
}}
button.hex-approve:focus {{
  border-color: {HEX_TEXT};
}}
button.hex-deny {{
  background-color: {HEX_BUTTON};
  color: {HEX_TEXT_SECONDARY};
  border-color: {HEX_BORDER};
}}
button.hex-deny:hover {{
  background-color: {HEX_HOVER};
  color: {HEX_TEXT};
}}
.hex-proposed {{
  background-color: {HEX_DEEP};
  color: {HEX_TEXT};
  border: 1px solid {HEX_BORDER};
  border-radius: 10px;
  padding: 10px 12px;
  font-size: 12px;
}}
.hex-countdown {{
  color: {HEX_MUTED};
  font-size: 12px;
}}
.qviendo-annotations, .qviendo-annotations > * {{
  background-color: transparent;
  background-image: none;
}}
"""

_APPLIED_DISPLAYS: set = set()


def reset_theme_cache() -> None:
    """Testing helper: forget which displays already got the provider."""
    _APPLIED_DISPLAYS.clear()


def apply_theme(Gtk, Gdk) -> bool:
    """Apply Hex CSS once per display (returns True if applied now)."""
    try:
        display = Gdk.Display.get_default()
    except Exception:
        display = None
    key = id(display) if display is not None else "none"
    if display is None or key in _APPLIED_DISPLAYS:
        return False
    provider = Gtk.CssProvider()
    provider.load_from_data(HEX_CSS.encode("utf-8"))
    priority = getattr(Gtk, "STYLE_PROVIDER_PRIORITY_USER", 800)
    Gtk.StyleContext.add_provider_for_display(display, provider, priority)
    try:
        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.set_property("gtk-application-prefer-dark-theme", True)
    except Exception:
        pass
    _APPLIED_DISPLAYS.add(key)
    return True


__all__ = [
    "HEX_ACCENT",
    "HEX_ALERT",
    "HEX_BG",
    "HEX_BORDER",
    "HEX_BUTTON",
    "HEX_CSS",
    "HEX_DEEP",
    "HEX_FONT",
    "HEX_HOVER",
    "HEX_MUTED",
    "HEX_ON_ACCENT",
    "HEX_PALETTE",
    "HEX_RADIUS",
    "HEX_TEXT",
    "HEX_TEXT_SECONDARY",
    "apply_theme",
    "reset_theme_cache",
]

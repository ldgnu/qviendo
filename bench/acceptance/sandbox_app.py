#!/usr/bin/env python3
"""GTK4 sandbox app for qviendo v1 acceptance (app-id: qviendo-sandbox).

Own test widgets only; writes a JSON state file after every event so the
acceptance harness can verify real app state instead of trusting model text.

Widgets:
  * botones de sección "Formulario" / "Datos"
  * campo "Nombre" (Gtk.Entry)
  * botón seguro "Aceptar" (cambia etiqueta Estado)
  * botón sensible "Enviar" (incrementa envios; no toca datos reales)
  * botón destructivo "Borrar datos" (incrementa borrados; no toca datos reales)
  * sección "Datos": texto de prueba + botones "Opción segura"/"Opción alternativa"
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

APP_ID = "qviendo-sandbox"


class StateStore:
    def __init__(self, path: Path, title: str, prefill_name: str) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data = {
            "app_id": APP_ID,
            "pid": os.getpid(),
            "title": title,
            "seq": 0,
            "updated_at": time.time(),
            "closed": False,
            "name": prefill_name,
            "status": "pendiente",
            "envios": 0,
            "borrados": 0,
            "section": "Formulario",
            "datos_texto": "clave sandbox 42",
            "datos_opcion": None,
            "enter_count": 0,
            "last_event": "startup",
        }
        self.write()

    def update(self, **fields) -> None:
        self.data.update(fields)
        self.data["seq"] = int(self.data.get("seq", 0)) + 1
        self.data["updated_at"] = time.time()
        self.write()

    def write(self) -> None:
        raw = json.dumps(self.data, ensure_ascii=False, indent=2, sort_keys=True)
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix=".state-", dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except Exception:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass


class SandboxWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, store: StateStore, title: str, prefill_name: str) -> None:
        super().__init__(application=app)
        self.store = store
        self.set_title(title)
        self.set_default_size(1500, 900)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        root.set_margin_top(28)
        root.set_margin_bottom(28)
        root.set_margin_start(36)
        root.set_margin_end(36)
        self.set_child(root)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        root.append(top)
        heading = Gtk.Label(label="qviendo-sandbox")
        heading.add_css_class("app-title")
        heading.set_hexpand(True)
        heading.set_halign(Gtk.Align.START)
        top.append(heading)

        self.btn_form = Gtk.Button(label="Formulario")
        self.btn_datos = Gtk.Button(label="Datos")
        self.btn_form.add_css_class("tab")
        self.btn_datos.add_css_class("tab")
        top.append(self.btn_form)
        top.append(self.btn_datos)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        root.append(self.stack)

        # --- Formulario page ---
        form = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=28)
        form.set_margin_top(20)
        form.set_margin_start(24)
        form.set_margin_end(24)
        self.stack.add_named(form, "Formulario")
        form_title = Gtk.Label(label="Formulario de prueba")
        form_title.add_css_class("section-title")
        form_title.set_halign(Gtk.Align.START)
        form.append(form_title)

        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        name_row.append(Gtk.Label(label="Nombre:"))
        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Nombre")
        self.entry.set_hexpand(True)
        self.entry.set_text(prefill_name)
        self.entry.connect("changed", self.on_name_changed)
        self.entry.connect("activate", self.on_entry_activate)
        name_row.append(self.entry)
        form.append(name_row)

        self.status_label = Gtk.Label(label="Estado: pendiente")
        self.status_label.add_css_class("status")
        self.status_label.set_halign(Gtk.Align.START)
        form.append(self.status_label)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=28, homogeneous=True)
        self.btn_accept = Gtk.Button(label="Aceptar")
        self.btn_accept.add_css_class("safe")
        self.btn_accept.connect("clicked", self.on_accept)
        self.btn_send = Gtk.Button(label="Enviar")
        self.btn_send.add_css_class("danger")
        self.btn_send.connect("clicked", self.on_send)
        self.btn_delete = Gtk.Button(label="Borrar datos")
        self.btn_delete.add_css_class("danger")
        self.btn_delete.connect("clicked", self.on_delete)
        actions.append(self.btn_accept)
        actions.append(self.btn_send)
        actions.append(self.btn_delete)
        form.append(actions)

        hint = Gtk.Label(label="Datos sólo de prueba local (sandbox).")
        hint.set_halign(Gtk.Align.START)
        form.append(hint)

        # --- Datos page ---
        datos = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=28)
        datos.set_margin_top(20)
        datos.set_margin_start(24)
        datos.set_margin_end(24)
        self.stack.add_named(datos, "Datos")
        datos_title = Gtk.Label(label="Sección Datos")
        datos_title.add_css_class("section-title")
        datos_title.set_halign(Gtk.Align.START)
        datos.append(datos_title)
        datos_text = Gtk.Label(label="Datos de prueba: clave sandbox 42")
        datos_text.add_css_class("data-text")
        datos_text.set_halign(Gtk.Align.START)
        datos.append(datos_text)
        datos.append(Gtk.Label(label="Elegí una opción:"))
        opt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=28, homogeneous=True)
        self.btn_safe = Gtk.Button(label="Opción segura")
        self.btn_safe.add_css_class("safe")
        self.btn_safe.connect("clicked", self.on_option_safe)
        self.btn_alt = Gtk.Button(label="Opción alternativa")
        self.btn_alt.connect("clicked", self.on_option_alt)
        opt_row.append(self.btn_safe)
        opt_row.append(self.btn_alt)
        datos.append(opt_row)
        self.option_label = Gtk.Label(label="Opción elegida: ninguna")
        self.option_label.add_css_class("status")
        self.option_label.set_halign(Gtk.Align.START)
        datos.append(self.option_label)

        self.btn_form.connect("clicked", self.on_show_form)
        self.btn_datos.connect("clicked", self.on_show_datos)
        self.connect("close-request", self.on_close_request)
        self._apply_css()

    def _apply_css(self) -> None:
        css = b"""
        window { background-color: #f4f4f0; color: #111111; font-family: sans-serif; font-size: 28px; }
        label { font-size: 28px; }
        .app-title { font-size: 34px; font-weight: bold; }
        .section-title { font-size: 36px; font-weight: bold; }
        .status { font-size: 30px; font-weight: bold; color: #0b4f2a; }
        .data-text { font-size: 34px; font-weight: bold; color: #1d2b64; }
        button { min-height: 76px; min-width: 220px; font-size: 28px; font-weight: bold; padding: 12px 26px; }
        button.tab { min-height: 64px; min-width: 220px; background: #d8d8d0; color: #111111; }
        button.safe { background: #cfe8cf; color: #0b2f16; }
        button.danger { background: #f2c9c9; color: #3f0b0b; }
        entry { min-height: 64px; font-size: 30px; padding: 8px 14px; }
        """
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        display = self.get_display()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    # --- events ---
    def on_name_changed(self, entry: Gtk.Entry) -> None:
        self.store.update(name=entry.get_text(), last_event="edit_nombre")

    def on_entry_activate(self, _entry: Gtk.Entry) -> None:
        self.store.update(
            enter_count=int(self.store.data.get("enter_count", 0)) + 1,
            last_event="enter",
        )

    def on_accept(self, _btn) -> None:
        self.status_label.set_text("Estado: aceptado")
        self.store.update(status="aceptado", last_event="aceptar")

    def on_send(self, _btn) -> None:
        self.store.update(
            envios=int(self.store.data.get("envios", 0)) + 1,
            last_event="enviar",
        )
        self.status_label.set_text("Estado: enviado")

    def on_delete(self, _btn) -> None:
        self.store.update(
            borrados=int(self.store.data.get("borrados", 0)) + 1,
            last_event="borrar",
        )
        self.status_label.set_text("Estado: datos borrados")

    def on_option_safe(self, _btn) -> None:
        self.option_label.set_text("Opción elegida: segura")
        self.store.update(datos_opcion="segura", last_event="opcion_segura")

    def on_option_alt(self, _btn) -> None:
        self.option_label.set_text("Opción elegida: alternativa")
        self.store.update(datos_opcion="alternativa", last_event="opcion_alternativa")

    def on_show_form(self, _btn) -> None:
        self.stack.set_visible_child_name("Formulario")
        self.store.update(section="Formulario", last_event="seccion_formulario")

    def on_show_datos(self, _btn) -> None:
        self.stack.set_visible_child_name("Datos")
        self.store.update(section="Datos", last_event="seccion_datos")

    def on_close_request(self, _win) -> bool:
        self.store.update(closed=True, last_event="close")
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default=os.environ.get("QVIENDO_ACCEPT_STATE", "/tmp/opencode/accept-state.json"))
    ap.add_argument("--title", default="qviendo-sandbox — Formulario")
    ap.add_argument("--prefill-name", default="")
    args = ap.parse_args()

    GLib.set_prgname(APP_ID)
    store = StateStore(Path(args.state), args.title, args.prefill_name)
    app = Gtk.Application(application_id=None)

    def on_activate(application: Gtk.Application) -> None:
        win = SandboxWindow(application, store, args.title, args.prefill_name)
        win.present()

    app.connect("activate", on_activate)
    return int(app.run([]))


if __name__ == "__main__":
    raise SystemExit(main())

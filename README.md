# qviendo (`qviendo`)

Asistente de escritorio operado por IA para Linux / Gentoo / **River 0.5.2 + qwertywm**
(actual) con soporte para **Sway** (Wayland) e **i3** (X11) (estilo Skydive).
Estado actual: **v1b** (v1a: loop de texto end-to-end, daemon/control/CLI `qviendo do`,
brain adapter OpenCode dedicado con fallback, policy/confirm/límites/kill switch, data
dir privado; v1b: overlay GTK4 layer-shell interactivo con HUD/panel/modal/anotaciones,
click-through, handshake hide/show y captura en RAM `grim`).
El plan completo está en `.hermes/plans/plan-v1.md`; setup del WM en `docs/wm-setup.md`.

Nota de seguridad: si el monitor `evdev` no está disponible (módulo/permisos), el daemon
rechaza `qviendo do` por defecto. Para modo test explícito:
`qviendo daemon --ensure --allow-no-evdev` (ver `qviendo doctor`).

## Uso rápido (sin instalar)

```bash
PYTHONPATH=src python3 -m qviendo --help
PYTHONPATH=src python3 -m qviendo doctor
PYTHONPATH=src python3 -m qviendo status
```

`doctor` imprime un reporte JSON por stdout. **Nunca** imprime valores de variables de
entorno ni tokens; solo presencia/ausencia y disponibilidad de dependencias.
El check `compositor` usa `qwertywmctl get state` en River/qwertywm, `i3-msg -t get_tree`
+ `get_outputs` en i3, `swaymsg -t get_tree` en Sway o CUL `focused_window` como fallback.
`doctor` es adaptativo: en Wayland exige `grim`/`wtype`/`Gtk4LayerShell`; en i3/X11 no
los exige y requiere captura X11 (`maim` o `ffmpeg` x11grab), `xdotool`, `i3-msg`/`I3SOCK`
y overlay GTK4/GdkX11. Se reporta `compositor` (`qwertywm`/`river`/`sway`/`i3`/`desconocido`).

Subcomandos v1b:

- `qviendo doctor` — chequeos de entorno (JSON), incluye data dir dedicado/credenciales (sin valores)
  y check informativo `data_destination` (provider/modelo destino, sin red).
- `qviendo do "instrucción"` `[--wait]` — inicia sesión de texto en el daemon (modo `drive` actual).
  - `--dry-run`: captura una vez, consulta al brain una vez, valida contrato/policy, anota en overlay
    lo que haría (click/type_text/press_key sensibles como “requeriría confirmación”), **no ejecuta**
    nada, no pide confirmación y termina `DONE` sin recapturas.
  - `--guide`: igual que `--dry-run` pero explicando/guía; nunca ejecuta acciones.
  - `--private` / `--capture-mode window`: captura sólo la ventana enfocada (recorte en RAM) en vez
    del output completo; default `--capture-mode output`. También `QVIENDO_CAPTURE_MODE=window`.
- `qviendo label "texto" [--ttl-ms 5000]` — anotación de texto directa al overlay (sin daemon/brain/captura).
- `qviendo open <ruta|url|files|downloads|app>` — abre con `xdg-open` (argv lista, sin shell).
- `qviendo consent` — muestra qué se guardaría (no crea/modifica archivo);
  `qviendo consent --accept` escribe `~/.config/qviendo/consent.json` (0600;
  informativo, todavía no bloquea `do`).
- `qviendo status` — consulta el daemon local por socket; incluye `run_mode` y `capture_mode`.
- `qviendo stop` — kill switch vía socket del daemon (aborta la sesión activa <200 ms).
- `qviendo confirm approve|deny` — responde la confirmación pendiente (WAITING_CONFIRM).
- `qviendo resume` — reanuda una sesión PAUSED_HUMAN.
- `qviendo hotkey toggle|mode` — hotkey vía socket (stub v1a).
- `qviendo daemon [--ensure]` — daemon de sesión/control (socket `$XDG_RUNTIME_DIR/qviendo/control.sock`).
- `qviendo overlay --check` — chequea GTK4 + Gtk4LayerShell y reporta qué falta.
- `qviendo overlay [--dev]` — overlay skeleton; `--dev` usa ventana GTK4 normal claramente
  marcada como fallback de desarrollo (NO layer-shell).

Cerebro: server OpenCode dedicado con data dir privado y limpieza por turno; ver
`docs/opencode-privacy.md`.

## Entorno gráfico (River/qwertywm, Sway, i3/X11)

Contexto de ventana sin dependencia de `swaymsg` (`src/qviendo/compositor.py`):
`qwertywmctl get state` entrega ventana enfocada (`app_id`, título, workspace,
geometría), output enfocado (`name`, `usable`, tamaño) y cantidad de pantallas.
En Sway se usa `swaymsg -t get_tree` y en i3 `i3-msg -t get_tree` + `get_outputs`
(con `window_properties.class` → `app_id` lowercase y fórmula `rect` global +
`window_rect` relativo); fallback `computer-use-linux focused_window`. Captura:
`grim -o <output>` en Wayland; `maim` o `ffmpeg x11grab` en X11. Overlay:
`Gtk4LayerShell` en Wayland y `gtk-x11` sin decoración en i3 (`annotations_available`
depende de compositor/picom). Snippets: `contrib/qwertywm/qviendo.conf`,
`contrib/sway/qviendo.conf` (`swaymsg reload`) y `contrib/i3/qviendo.conf`
(`i3-msg reload`); detalle en `docs/wm-setup.md`.

Hotkeys/autostart en `contrib/qwertywm/qviendo.conf` (sourcear desde
`~/.config/qwertywm/config`, que es un shell script; aplicar con backup + OK humano):

```sh
command -v qviendo >/dev/null 2>&1 && (qviendo daemon --ensure >/dev/null 2>&1 &)
qwertywmctl bind Control+space spawn qviendo hotkey toggle
qwertywmctl bind Control+Alt+d spawn qviendo hotkey mode
```

`qwertywmctl` (wrapper de weirctl) acepta `Control`/`Ctrl` como alias y los mismos
nombres de tecla que Sway (`space`, `d`). Para Sway seguir usando
`contrib/sway/qviendo.conf`. Detalle y troubleshooting: `docs/wm-setup.md`.

## Instalación (scripts en dry-run por defecto)

```bash
./scripts/install-user.sh          # muestra qué haría
./scripts/install-user.sh --apply  # crea venv --system-site-packages (no corre pip)
./scripts/install-system.sh        # muestra qué haría (no requiere root)
./scripts/install-system.sh --apply # requiere root/sudo; NO ejecutado en v0
```

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Privacidad

Los frames se capturan con `grim -o <output enfocado> -` (fallback `grim -` completo),
se redimensionan y codifican JPEG en memoria (`BytesIO`), sin escribir imágenes a disco.
El overlay se oculta mediante handshake `hide <seq>` → `ACK` → captura → `show`; si no
hay ACK, la captura aborta. `--private` recorta la captura a la ventana enfocada.
Los frames de pantalla se envían al modelo/provider de tu suscripción opencode-go
(`opencode-go/deepseek-v4.1-flash`); ver check `data_destination` en doctor.
Notas opcionales por app en `~/.config/qviendo/apps.json`
(`{"<app_id>": "nota"}`, prefijo `app*` soportado) se inyectan al prompt sólo si
coincide la app enfocada y nunca se loguean en `sessions.jsonl`. El smoke real del overlay (`scripts/smoke_overlay.py`) corre en River
con `wtype` para el modal; ver `docs/opencode-p0.md` para hallazgos del spike P0 de
opencode y `docs/wm-setup.md` para River/qwertywm.

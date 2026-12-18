# qviendo (`qviendo`)

Asistente de escritorio operado por IA para Linux / Gentoo / **River 0.5.2 + qwertywm**
(actual) con soporte alternativo para **Sway** (estilo Skydive).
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
El check `compositor` usa `qwertywmctl get state` en River/qwertywm, `swaymsg -t get_tree`
en Sway o CUL `focused_window` como fallback; `swaymsg` no es requerido si `qwertywmctl`
responde y se reporta `compositor` (`qwertywm`/`river`/`sway`/`desconocido`).

Subcomandos v1b:

- `qviendo doctor` — chequeos de entorno (JSON), incluye data dir dedicado/credenciales (sin valores).
- `qviendo do "instrucción"` `[--wait]` — inicia sesión de texto en el daemon.
- `qviendo status` — consulta el daemon local por socket.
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

## Entorno gráfico (River/qwertywm; Sway alternativo)

Contexto de ventana sin dependencia de `swaymsg` (`src/qviendo/compositor.py`):
`qwertywmctl get state` entrega ventana enfocada (`app_id`, título, workspace,
geometría), output enfocado (`name`, `usable`, tamaño) y cantidad de pantallas.
En Sway se usa `swaymsg -t get_tree`; fallback `computer-use-linux focused_window`.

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

Los frames se capturan con `grim` (funciona en River y Sway), se redimensionan y
codifican JPEG en memoria (`BytesIO`), sin escribir imágenes a disco. El overlay se
oculta mediante handshake `hide <seq>` → `ACK` → captura → `show`; si no hay ACK, la
captura aborta. El smoke real del overlay (`scripts/smoke_overlay.py`) corre en River
con `wtype` para el modal; ver `docs/opencode-p0.md` para hallazgos del spike P0 de
opencode y `docs/wm-setup.md` para River/qwertywm.

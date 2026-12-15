# qviendo (`qviendo`)

Asistente de escritorio operado por IA para Linux / Gentoo / Sway (estilo Skydive).
Estado actual: **v1a** (loop de texto end-to-end: daemon/control/CLI `qviendo do`,
brain adapter OpenCode dedicado con fallback, sesión con policy/confirm/límites/kill
switch, data dir privado y cleanup WAL por turno, overlay skeleton y captura en RAM).
El plan completo está en `.hermes/plans/plan-v1.md`.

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

Subcomandos v1a:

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

Los frames se capturan con `grim`, se redimensionan y codifican JPEG en memoria
(`BytesIO`), sin escribir imágenes a disco. El overlay se oculta mediante handshake
`hide <seq>` → `ACK` → captura → `show`; si no hay ACK, la captura aborta.
Ver `docs/opencode-p0.md` para hallazgos reales del spike P0 de opencode.

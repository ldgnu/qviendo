# qviendo (`qviendo`)

Asistente de escritorio operado por IA para Linux / Gentoo / Sway (estilo Skydive).
Estado actual: **v0** (doctor, scaffolding, overlay skeleton, captura en RAM, executor CUL
mínimo, monitor evdev y spike P0 de opencode). El plan completo está en
`.hermes/plans/plan-v1.md`.

## Uso rápido (sin instalar)

```bash
PYTHONPATH=src python3 -m qviendo --help
PYTHONPATH=src python3 -m qviendo doctor
PYTHONPATH=src python3 -m qviendo status
```

`doctor` imprime un reporte JSON por stdout. **Nunca** imprime valores de variables de
entorno ni tokens; solo presencia/ausencia y disponibilidad de dependencias.

Subcomandos v0:

- `qviendo doctor` — chequeos de entorno (JSON).
- `qviendo status` — consulta el daemon local por socket.
- `qviendo hotkey toggle|mode` — stub de hotkey vía socket del daemon.
- `qviendo stop` — kill switch vía socket del daemon.
- `qviendo daemon [--ensure]` — daemon stub (socket `$XDG_RUNTIME_DIR/qviendo/control.sock`).
- `qviendo overlay --check` — chequea GTK4 + Gtk4LayerShell y reporta qué falta.
- `qviendo overlay [--dev]` — overlay skeleton; `--dev` usa ventana GTK4 normal claramente
  marcada como fallback de desarrollo (NO layer-shell).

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

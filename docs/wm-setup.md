# Entorno gráfico: River + qwertywm (y compatibilidad Sway)

qviendo corre actualmente sobre **River 0.5.2 + qwertywm** (WM propio de Javi,
`/usr/local/bin/qwertywmctl`, wrapper de weirctl). Sway sigue soportado como
alternativa barata (fallback `swaymsg -t get_tree` y `contrib/sway/qviendo.conf`).

## Detección y contexto de ventana

`qviendo/compositor.py` resuelve el contexto de ventana foco/output sin
depender de `swaymsg`:

1. **qwertywm/River**: `qwertywmctl get state` (JSON con `focused_window`,
   `windows`, `outputs`, `focused_output`). Entrega `app_id`, `title`,
   `workspace`, geometría (`x,y,width,height` usando `actual_*`), output
   enfocado (`name`, `usable`, `width/height`) y si hay varias pantallas.
2. **Sway**: `swaymsg -t get_tree` (compatibilidad).
3. **CUL MCP** (`computer-use-linux`): `focused_window` vía
   `wlr-foreign-toplevel` (solo `app_id`/`title`/`window_id`, sin geometría ni
   output).

`qviendo doctor` reporta el check `compositor` con `compositor` detectado
(`qwertywm`/`river`/`sway`/`desconocido`), `source`, `parseable` y
`swaymsg_required: false`. `swaymsg` ya no está en la lista de binarios
requeridos: si `qwertywmctl get state` responde, el check pasa aunque `swaymsg`
no exista (caso actual: `riverctl` tampoco está instalado).

Verificación rápida en la sesión River:

```bash
qwertywmctl get state | jq '{focused_window, focused_output, outputs, windows: [.windows[] | {id, app_id, title, workspace, focused, x, y, actual_width, actual_height}]}'
PYTHONPATH=src python3 -m qviendo doctor | jq '.checks.compositor'
```

## Hotkeys y autostart

`~/.config/qwertywm/config` es un shell script sourceado por
`~/.config/river/init`. Snippet en `contrib/qwertywm/qviendo.conf`:

```sh
command -v qviendo >/dev/null 2>&1 && (qviendo daemon --ensure >/dev/null 2>&1 &)
qwertywmctl bind Control+space spawn qviendo hotkey toggle
qwertywmctl bind Control+Alt+d spawn qviendo hotkey mode
```

- Sintaxis real de qwertywm: `qwertywmctl bind <mods+key> spawn <cmd...>`. El
  parser (`core/keysym.go`) acepta `Control` y `Ctrl` (alias, case-insensitive),
  `Alt`, `Super`, `Shift`, y keysyms `space`/`d` (los mismos nombres que Sway).
- El config se sourcea en primer plano: el daemon debe ir en background con
  `--ensure` (no duplicar en `qwertywmctl reload-config`).
- `qviendo` debe estar en `PATH` (en la sesión de Javi:
  `$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/opt/bin`); si se usa desde el
  repo, ver las líneas comentadas con `env PYTHONPATH=... python3 -m qviendo`.
- Aplicar al config real **solo con backup y OK humano**:
  ```sh
  cp -a ~/.config/qwertywm/config ~/.config/qwertywm/config.bak-$(date +%Y%m%d-%H%M%S)
  # agregar: . ~/.config/qwertywm/qviendo.conf
  qwertywmctl reload-config
  ```

Para Sway se mantiene `contrib/sway/qviendo.conf` (`bindsym Control+space ...`,
`include` desde `~/.config/sway/config`).

## Overlay, captura e input en River

- `grim -` funciona en River (wlr-screencopy); `capture.py` y el smoke lo usan
  sin cambios.
- `Gtk4LayerShell` funciona en River 0.5.2: HUD click-through, anotaciones,
  panel/modal y handshake `hide`/`show` operan igual que en Sway.
- El modal de confirmación recibe teclas con `wtype` (virtual-keyboard) en la
  sesión River; el smoke real envía `y`/`n` con `wtype` y verifica
  `approve`/`deny`. `CUL` usa uinput/`wlr-foreign-toplevel` como alternativa.
- Smoke real:
  ```bash
  PYTHONPATH=src python3 scripts/smoke_overlay.py
  ```
  El proof de píxeles compara contra el baseline oculto (delta magenta) en vez
  de exigir 0 píxeles magenta absolutos, para tolerar contenido magenta del
  escritorio.

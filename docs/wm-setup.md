# Entorno gráfico: River/qwertywm, Sway e i3/X11

qviendo soporta tres WMs:
- **River 0.5.2 + qwertywm** (sesión Wayland actual; `qwertywmctl get state`)
- **Sway** (Wayland; `swaymsg -t get_tree`, `grim -o`, `Gtk4LayerShell`)
- **i3** (X11; `i3-msg -t get_tree` + `get_outputs`, captura `maim`/`ffmpeg x11grab`, overlay `gtk-x11` sin layer-shell)

`doctor` detecta la sesión (Wayland vs X11) y adapta los requisitos:
Wayland exige `grim`/`wtype`/`Gtk4LayerShell`; X11/i3 no los exige y en su
lugar requiere captura X11 (`maim` o `ffmpeg` con x11grab), `xdotool` (input
CUL X11), `i3-msg`/`I3SOCK` y overlay GTK4+GdkX11.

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
  `--ensure` (no se duplica al sourcear de nuevo). Se aplica sourceando el snippet/config
  o reiniciando la sesión (no existe `qwertywmctl reload-config`).
- `qviendo` debe estar en `PATH` (en la sesión de Javi:
  `$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/opt/bin`); si se usa desde el
  repo, ver las líneas comentadas con `env PYTHONPATH=... python3 -m qviendo`.
- Aplicar al config real **solo con backup y OK humano**:
  ```sh
  cp -a ~/.config/qwertywm/config ~/.config/qwertywm/config.bak-$(date +%Y%m%d-%H%M%S)
  # agregar: . ~/.config/qwertywm/qviendo.conf
  . ~/.config/qwertywm/config   # o reiniciar la sesión
  ```

Para Sway se mantiene `contrib/sway/qviendo.conf` (`bindsym Control+space ...`,
`include` desde `~/.config/sway/config`).

## Sway (Wayland)

- Captura: `grim -o <output> -` por output enfocado (fallback `grim -`).
- Overlay: `Gtk4LayerShell` (misma capa que River); modal con `wtype` para
  `y`/`n`; input CUL/uinput.
- Contexto: `swaymsg -t get_tree` (incluye `window_properties.class` como
  `app_id` lowercase para apps XWayland, geometría `rect`/`window_rect`).
- Hotkeys/autostart: `contrib/sway/qviendo.conf` con
  `include ~/.config/sway/qviendo.conf` y recarga `swaymsg reload`:

```sh
exec_always --no-startup-id sh -c 'command -v qviendo >/dev/null 2>&1 && qviendo daemon --ensure >/dev/null 2>&1 &'
bindsym Control+space exec --no-startup-id qviendo hotkey toggle
bindsym Control+Alt+d exec --no-startup-id qviendo hotkey mode
```

Paquetes Gentoo: `gui-wm/sway`, `gui-apps/grim`, `gui-apps/wtype`,
`gui-libs/gtk4-layer-shell`, `x11-misc/xdotool` (si hay apps XWayland).

## i3 (X11)

- Contexto: `i3-msg -t get_tree` + `i3-msg -t get_outputs`. Geometría global del
  cliente: `rect` es el rect global del contenedor y `window_rect` es relativo
  al contenedor, así que `x=rect.x+window_rect.x`, `y=rect.y+window_rect.y`,
  `width/height=window_rect.*` (fallback a `rect` si falta). `app_id` sale de
  `window_properties.class` (lowercase) o `instance`; `window_id` de `window`
  (id X11) o `id`.
- Captura: `detect_capture_backend` elige backend X11 cuando `compositor=="i3"`
  o sesión X11. Prefiere `maim -g WxH+X+Y -` (o `maim -` root) y si no está usa
  `ffmpeg -hide_banner -loglevel error -f x11grab -video_size WxH -i DISPLAY+X,Y
  -frames:v 1 -f image2pipe -vcodec png pipe:1` (sin `-video_size` para root;
  valida `DISPLAY`). `--private`/`capture_mode=window` captura directamente la
  región global de la ventana enfocada (o recorta en RAM). Sin `maim` ni
  `ffmpeg` responde `CaptureError` con instrucción de instalación.
- Overlay: `qviendo overlay --backend gtk-x11` (auto en sesión X11/i3) crea
  `Gtk.Window` X11 sin decoración con títulos `qviendo-overlay-hud|panel|modal|annotations`,
  fija `GDK_BACKEND=x11` y no requiere `Gtk4LayerShell`. HUD/anotaciones usan
  input region vacía; panel/modal reciben teclado y `y`/`n`/Esc como antes.
  Si `Gdk.Display.is_composited()` es False (i3 sin compositor), las
  anotaciones quedan deshabilitadas (`annotations_available:false`, warning),
  el contrato sigue aceptando `annotate`. Con `picom` (opcional) se habilitan
  fondo transparente y anotaciones. `status` reporta `backend` y
  `annotations_available`.
- Hotkeys/autostart: `contrib/i3/qviendo.conf`:

```sh
exec --no-startup-id sh -c 'command -v qviendo >/dev/null 2>&1 && qviendo daemon --ensure >/dev/null 2>&1 &'
bindsym Control+space exec --no-startup-id qviendo hotkey toggle
bindsym Control+Alt+d exec --no-startup-id qviendo hotkey mode
# opcional: for_window [title="^qviendo-overlay"] floating enable, border none
```

  Agregar `include ~/.config/i3/qviendo.conf` en `~/.config/i3/config` y
  recargar con `i3-msg reload` (no tocar configs reales sin backup/OK humano).
- Paquetes Gentoo: `x11-wm/i3`, `x11-apps/xdotool`, `media-video/ffmpeg`
  (x11grab) o `x11-misc/maim`, `gui-libs/gtk` (Gtk4 + GdkX11), `x11-misc/picom`
  (opcional). Input: CUL usa X11/xdotool; no se requiere `wtype` ni `grim`.

## Voz en River/qwertywm (hotkeys aplicados)

Hotkeys ya aplicados en `~/.config/qwertywm/qviendo.conf`:
`Control+space` → `qviendo hotkey toggle`, `Control+Alt+d` → `qviendo hotkey mode`.

- `Control+Alt+d`: alterna `text` ↔ `voice` (overlay muestra el modo; persiste en
  `$XDG_STATE_HOME/qviendo/voice_mode.json`). El daemon auto-inicia el overlay
  al arrancar (o si murió) y lo cierra al apagarse; `qviendo status` debe
  mostrar `overlay: running`.
- En modo texto `Control+space` muestra/enfoca el panel de texto del overlay
  (`show_panel`); el segundo `Control+space` lo oculta (`hide_panel`).
- En modo `voice`, `Control+space` inicia `pw-record` 16 kHz mono s16 a stdout
  (RAM, overlay “Escuchando…”). Segundo `Control+space`, auto-silencio (0.8 s
  tras voz) o tope 20 s cortan; transcribe con Groq `whisper-large-v3` y lanza
  la instrucción `do` automáticamente mostrando el transcript en el HUD.
- `qviendo stop`, doble Esc o SIGTERM cancelan grabación/transcripción y
  terminan `pw-record`.
- Pausa por input humano: el overlay avisa `PAUSED_HUMAN`; en modo voz
  `Ctrl+Space` cancela la orden vieja y arranca nueva escucha; `qviendo resume`
  reanuda la pausada si no se lanzó una nueva.
- Atajos reales en el prompt: escritorios 1..10 `Super+1..Super+0`, DP-3 11..20
  `Alt+1..Alt+0`, lanzador `Super+Shift+Return`; apps con `open_app`.
- Key Groq: env `GROQ_API_KEY` o `~/.config/groq/api_key` (0600; nunca se
  imprime ni loguea).
- Pruebas manuales: `qviendo listen` (o `--run`), `qviendo transcribe archivo.wav`.
- Estado issue #2: captura RAM+VAD/PTT, adapter Groq default + dormidos,
  integración daemon/CLI/overlay y tests unitarios/integración listos;
  pendiente benchmark formal de ≥40 frases y prueba manual de micrófono real.

## Overlay, captura e input en River

- Captura por output enfocado: `qwertywmctl get state` informa
  `focused_output`/`outputs` (con `x,y,width,height`) y el workspace de la
  ventana enfocada; `capture.py` usa `grim -o <output> -` (verificado en esta
  sesión: `grim -` da 3000×1920 combinado, `grim -o HDMI-A-1 -` da 1920×1080 y
  `grim -o DP-3 -` da 1080×1920). El frame JPEG queda en RAM (máx 1280×720) y
  guarda `output` + `output_rect` global. Si no hay `qwertywmctl`/output o
  `grim -o` falla, hace fallback a `grim -` de escritorio completo.
- Mapeo de coordenadas: las coords del modelo siguen en píxeles del frame
  enviado; `_scale_action_to_desktop` escala por `output.width/frame.width`
  (o `orig_width/frame.width` en fallback) y suma el offset global
  (`output.x`, `output.y`) para `click`/`scroll`/`drag`. El prompt del brain
  indica el output capturado y que las coords son de ESE output, no del
  escritorio combinado. `qviendo do --private` (o `--capture-mode window` /
  `QVIENDO_CAPTURE_MODE=window`) recorta en RAM la PNG del output al rect de la
  ventana enfocada (`windows[].x,y,actual_width,actual_height`, que en
  qwertywm son coords globales; se resta el origen del output y se guarda como
  `output_rect` global). Sin geometría válida cae a modo `output` con warning.
- `Gtk4LayerShell` funciona en River 0.5.2: HUD click-through, anotaciones,
  panel/modal y handshake `hide`/`show` operan igual que en Sway.
- El modal de confirmación recibe teclas con `wtype` (virtual-keyboard) en la
  sesión River; el smoke real envía `y`/`n` con `wtype` y verifica
  `approve`/`deny`. `CUL` usa uinput/`wlr-foreign-toplevel` como alternativa.
- Limitación River: no hay activación exacta por `window_id`/`app_id`
  (`activate_window` no funciona; `doctor` lo reporta como warning
  `exact_activation:false` cuando las capabilities requeridas están OK). El
  loop qviendo usa el `focused_window` real de `qwertywmctl get state`; el
  sandbox de aceptación se enfoca sólo con comandos del WM
  (`qwertywmctl view <workspace>` / `qwertywmctl focus next` hasta que
  `qwertywmctl get state` muestre `focused_window` con app_id
  `qviendo-sandbox`), nunca con `activate_window` ni clicks sintéticos. Ver
  `docs/cul-mapping.md`.
- Aceptación sandbox v1:
  ```bash
  cd /home/ldgnu/Proyectos/qviendo
  PYTHONPATH=src python3 bench/acceptance/run.py   # o --only T1,T2
  ```
  El harness usa daemon/overlay aislados, sólo interactúa con la ventana
  `qviendo-sandbox`, escribe `bench/acceptance/results/report.{md,json}` y al
  final limpia daemon, overlay, app, sesiones OpenCode y WAL privado.
- Smoke real:
  ```bash
  PYTHONPATH=src python3 scripts/smoke_overlay.py
  ```
  El proof de píxeles compara contra el baseline oculto (delta magenta) en vez
  de exigir 0 píxeles magenta absolutos, para tolerar contenido magenta del
  escritorio.

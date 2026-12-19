# Mapeo qviendo → computer-use-linux (CUL 0.7.68, MCP stdio)

Verificado con una llamada real `tools/list` al server `computer-use-linux mcp`
(fixture: `tests/fixtures/cul_tools.json`). CUL 0.7.68 **no** expone subcomandos
CLI de input (`click`, `type_text`, etc.); el input se envía por MCP stdio
(`tools/call`) con las tools `click`, `drag`, `type_text`, `press_key`, `scroll`.

## Variables de entorno

`executor.py` no hereda `os.environ` completo: solo pasa una allowlist
(`PATH`, `HOME`, `XDG_RUNTIME_DIR`, `WAYLAND_DISPLAY`, `DISPLAY`, `SWAYSOCK`,
`XDG_SESSION_TYPE`, `XDG_CURRENT_DESKTOP`, `DBUS_SESSION_BUS_ADDRESS`) y fija:

- `COMPUTER_USE_LINUX_INDICATOR=0`
- `COMPUTER_USE_LINUX_ENABLE_SHELL=0`
- `COMPUTER_USE_LINUX_ENABLE_REPL=0`

## Tabla de traducción

| Acción protocolo 1 | Tool CUL | Argumentos CUL | Notas / validación |
|---|---|---|---|
| `click` | `click` | `x`, `y`, `button` (`left`/`right`/`middle`) | CUL `click` **no** acepta `modifiers`; `actions.py` rechaza `click.modifiers` con `ActionValidationError` (y el executor también lanza `UnsupportedAction`). |
| `double_click` | `click` | `x`, `y`, `button`, `click_count=2` | `click_count` está en el schema real. |
| `right_click` | `click` | `x`, `y`, `button="right"` | — |
| `drag` | `drag` | `start_x`, `start_y`, `end_x`, `end_y` | CUL `drag` solo arrastra con botón izquierdo y **no** tiene `duration_ms` ni `button`; `actions.py` rechaza `duration_ms` y cualquier `button != "left"`. |
| `type_text` | `type_text` | `text` | — |
| `press_key` | `press_key` | `key` (+ `title` si viene `target`) | `keys` se pasa tal cual (CUL acepta `Return`, `KP_Enter`, `Ctrl+L`, etc.); `target` se mapea a `title` (substring de título de ventana del schema real). |
| `scroll` | `scroll` | `x`, `y`, `direction`, `pages` | `amount` 1..20 se interpreta en notches: `pages = max(0.2, amount / 5.0)` (CUL documenta 5 notches por página; cualquier valor envía al menos un notch). |
| `wait` | — | — | Espera local cancelable en slices de ≤50 ms; comprueba `abort_event` (kill/pause) y lanza `ExecutorAborted`. No llama a CUL. |
| `annotate` | — | — | Solo overlay (no input). |
| `ask_confirm` / `done` | — | — | Manejados por el controlador/policy, no por executor. |

## Contexto de ventana en River/qwertywm

En River 0.5.2 + qwertywm el contexto de ventana usa `qwertywmctl get state`
(`qviendo/compositor.py`); CUL consulta el foco por `wlr-foreign-toplevel`
(`focused_window`/`list_windows`, sin geometría ni workspace) y `swaymsg` queda
como compatibilidad Sway. `doctor` reporta `compositor` y no exige `swaymsg` si
qwertywm responde.

### Limitación de activación exacta en River (no usar `activate_window`)

En River/qwertywm no existe activación exacta por `window_id`/`app_id`:
`computer-use-linux doctor` emite el blocker
`Exact window activation is unavailable; app-level focus may work, but
window_id/title/terminal-targeted input cannot be verified.` que
`qviendo doctor` clasifica como **warning** cuando
`can_register_mcp_tools && can_send_development_input && can_query_windows`
son true (reporta `exact_activation: false`); si falta una capability requerida
o hay otro blocker (p. ej. uinput) sigue **blocked**.

Por eso en River/qwertywm **no se usa `activate_window`** en el loop:
`qviendo` se apoya en el `focused_window` real que reporta `qwertywmctl get
state`, el sandbox de aceptación se lanza enfocado (y si hace falta se enfoca
con un click dentro de su propia geometría, con `focus-follows-cursor on`), y
`qwertywmctl toggle-fullscreen` sólo se invoca cuando el foco ya es la ventana
propia. `press_key` con `target`/`title` tampoco está garantizado en River; el
loop envía input al foco actual sin target.

## Fixture y tests

- `tests/fixtures/cul_tools.json` contiene los `inputSchema` reales de las 5 tools
  obtenidos por MCP stdio.
- `tests/test_executor.py` valida que cada argumento traducido exista en
  `properties` y que los campos `required` estén presentes, además de probar
  `wait` cancelable, el entorno mínimo y un server MCP falso (sin input real).

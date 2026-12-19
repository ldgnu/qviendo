# Plan v1 — `qviendo` (`qviendo`): escritorio operado por IA al estilo Skydive (Linux / Gentoo / River+qwertywm, Sway, i3/X11)

- Fecha: 2026-12-14
- Estado: **propuesta v1 para revisión humana / judge**. No hay código de app ni cambios de sistema aplicados.
- Repo destino: `/home/ldgnu/Proyectos/qviendo` — **LOCAL, sin remoto GitHub y sin push**. Nota de entrega: el sandbox de este subagente bloqueó escritura fuera de `qwerty-harness` (`external_directory`), incluido `/home/ldgnu/Proyectos/qviendo` y `/tmp/opencode`; este archivo quedó en `qwerty-harness/.hermes/plans/qviendo-plan-v1.md` para que el primario lo copie a `/home/ldgnu/Proyectos/qviendo/.hermes/plans/plan-v1.md` y haga `git init -b main`.
- CLI: `qviendo`. Sin deploy, sin tocar secrets.
- Base técnica verificada por la sesión padre: Gentoo amd64 + OpenRC, Sway 1.12 (wlroots) sobre Wayland, RX 6600 8 GB, i5-10400F, 15 GiB RAM; `wtype`, `grim`, `slurp`, PipeWire/`pw-record`, `ffmpeg`, Python 3 con `gi`/GTK/PIL/`requests`/`httpx`, Go, Cargo, `gh` OK; `opencode` v2.3.2 con API local v2 y `opencode-go` OAuth activo; `computer-use-linux` (Rust/MIT) como base de manos+ojos para Sway; sin Node instalado.
- **Decisiones cerradas del humano**:
  - Cerebro primario del loop: **`opencode-go/deepseek-v4.1-flash`** (visión text+image, capabilities `tools=true`, 1M ctx, $0.15/$0.60 por M), acceso vía **API local de opencode v2** con la suscripción OAuth activa; **sin `FREELLMAPI_API_KEY`** como dependencia.
  - Fallback opcional (solo si falla el primario): modelos gratis del provider `opencode-go` (`muse-ember-1.1-free`, `subq-savant-1.4-free`) y `freellmapi` `gemini-3.6-flash` (este último solo si el humano habilita `FREELLMAPI_API_KEY`). No hay benchmark obligatorio de otros modelos de visión.
  - El resto del pedido sigue igual: paridad funcional con Skydive, 4+ opciones de STT con benchmark real, overlay propio, guardarraíles, repo local.

---

## 1. Decisiones principales (resumen ejecutivo)

| # | Decisión | Por qué |
|---|---|---|
| D1 | **Cerebro fijo: `opencode-go/deepseek-v4.1-flash` vía API local de opencode v2**. El daemon no guarda ni lee tokens OAuth; opencode autentica. Adapter aislado `brain/opencode.py`. | Decisión cerrada; suscripción ya activa, visión text+image, contexto amplio y bajo costo. |
| D2 | **Fallback en cadena, no benchmark de modelos**: si el primario falla (429/5xx/timeout/auth), intentar `opencode-go/muse-ember-1.1-free` → `opencode-go/subq-savant-1.4-free` → opcionalmente `freellmapi/gemini-3.6-flash` si está configurado. | Cumple la decisión del humano; no gastar tiempo comparando modelos de visión. |
| D3 | **No usar opencode como orquestador del loop en caliente** (ni MCP `computer-use-linux` como ejecutor por defecto). `opencode` se usa como transporte de modelo; el controlador, el contrato de acciones, los guardarraíles y la latencia son nuestros. | Evita overhead de sesión/agente/MCP, permisos fuera del overlay, tool-calls no deterministas y persistencia de frames en sesiones de coding. Aunque el modelo tenga `tools=true`, en qviendo se invoca en perfil **sin tools expuestas**. |
| D4 | **Lenguaje: Python 3 + asyncio/httpx** para controlador/adapters/STT bench + **PyGObject/GTK4 + `gtk4-layer-shell`** para overlay; **`computer-use-linux` (Rust) como binario externo** para input/ventanas/AT-SPI. Fallback del overlay: helper C chico si falta typelib GI. | Todo lo necesario (GTK4, PIL, httpx, PipeWire, evdev vía paquete) ya está o es paquete Gentoo; iteración rápida; el código Rust de CUL se consume, no se reescribe. |
| D5 | **Overlay propio** (cursor/ripple, anotaciones, botón Stop, modal de confirmación, input texto/voz). `COMPUTER_USE_LINUX_INDICATOR=0` para no tener dos overlays. | CUL-indicator no tiene anotaciones ni UI interactiva; el nuestro controla el handshake `hide → captura → show` para que el overlay **nunca** entre en los screenshots. |
| D6 | **Contrato JSON estricto** de acciones + **policy engine fuera del modelo**; acciones sensibles requieren confirmación humana en modal; el modelo no puede aprobar su propia confirmación. | El modelo propone; el controlador valida y ejecuta. Prompt injection en pantalla no saltea la política. |
| D7 | **Privacidad por diseño**: frames y audio viven solo en RAM (memfd/tmpfs anónimo, sin archivos); logs solo de metadatos de acciones; sin shell ni filesystem para el modelo. | Paridad con “no guarda video/audio”. Validar en P0 si opencode persiste adjuntos de sesión; si persiste, resolverlo antes de v1. |
| D8 | **STT: 4+ opciones instaladas y benchmark head-to-head** (opencode-go audio, Groq whisper-large-v3, Qwen3-ASR-1.7B local, opencode voice gpt-live-1; `freellmapi` Gemini solo opcional). Se elige una por métrica, no por intuición. | El humano quiere elegir con datos reales en español rioplatense + jerga técnica. |
| D9 | **Sin deploy ni secretos**. Cambios de sistema (`/etc/udev`, config del WM actual **River/qwertywm** o Sway alternativo) con backup verificable y OK humano; scripts primero en dry-run. Repo local hasta que el humano decida remoto. | Reglas duras del harness. |

---

## 2. Paridad con Skydive (qué cubre `qviendo`)

| Feature Skydive | En `qviendo` | Fase |
|---|---|---|
| Video en vivo de pantalla + audio al modelo | Captura adaptativa con `grim` (Sway/wlr-screencopy, sin portal), JPEG downgrade + detección de cambio; audio por `pw-record` → STT o audio nativo `opencode-go` (`mimo-v2.6-flash` / `gemini-4-argon`). Sin video continuo 30 fps: se envía el último frame relevante por turno (y opcionalmente 2 frames). | v1/v2 |
| Click, tipear, mover ventanas, navegar apps | `computer-use-linux` CLI/JSON (Wayland: `wlr-foreign-toplevel` en River/qwertywm y Sway, `grim`, `wtype`, `/dev/uinput`, AT-SPI, `list/activate/move windows`); el contrato de acciones traduce a esas operaciones. | v0/v1 |
| Cursor visible + anotaciones (círculos, texto) | Overlay GTK4 layer-shell con cursor virtual/ripple, círculos/flechas/texto con TTL; se oculta antes de cada captura. | v1/v3 |
| Pausa y confirmación antes de acciones sensibles | `policy.py` + modal bloqueante; lista explícita (§8); timeout = denegar. | v1/v3 |
| Stop con botón o Esc Esc en 1 s | Botón Stop en overlay + `qviendo stop` + monitor evdev de teclado físico para doble Esc (≤1 s). | v0 |
| Velocidad de cursor Default/Fastest | Config `cursor_speed`; controla duración del glide visual / delay antes de dispatch. | v3 |
| Input humano tiene prioridad | Monitor evdev read-only de dispositivos físicos (filtra virtuales de CUL/wtype); si hay movimiento/tecla humana durante THINKING/EXECUTING → pausa y cancela. | v0/v1 |
| Privacidad: no guarda video/audio | Buffers en RAM; sin archivos de frames/audio; guardrail de auditoría de filesystem en tests. | v1/v2 |
| Hotkey global Control-Space, switch voz/texto Cmd-D | River/qwertywm `qwertywmctl bind Control+space spawn qviendo hotkey toggle`; `Control+Alt+d` → `qviendo hotkey mode` (equivalente `bindsym` en Sway alternativo). No se usa `Mod4+d` (launcher) ni `Ctrl+D` (EOF en terminales). Configurable. | v2 |
| Reacción rápida / OSWorld | Metas propias medidas: p50 turno de modelo, p50 fin-voz→acción, stop <200 ms, captura <100 ms. | v1/v2 bench |

---

## 3. Arquitectura

### 3.1 Componentes

1. **`qviendo` CLI / daemon de sesión** (Python): único dueño del estado de sesión; recibe comandos (hotkey, overlay, CLI), valida y ejecuta acciones, aplica policy, habla con el brain y con CUL.
2. **Captura (`capture.py`)**: `grim -o <output>` (o ventana/región) → PIL downscale máx. 1280×720 → JPEG q≈70 → hash/diff por tiles. Handshake con overlay: `hide(seq)` → espera ACK → captura → `show`.
3. **Overlay (`overlay.py` / helper GTK4 layer-shell)**: HUD click-through con estado, cursor/ripple, anotaciones; superficie interactiva separada para Stop / modal confirm / input texto.
4. **Brain adapter (`brain/`)**: interfaz `complete(messages, frames, audio?)`; primario `opencode.py` contra API local v2 con `deepseek-v4.1-flash`; cadena de fallback `opencode-go` free y `freellmapi.py` opcional.
5. **Contrato/validador (`actions.py`)**: JSON Schema + validación semántica (rangos, claves, límites); reparación una vez; nunca ejecuta texto libre del modelo.
6. **Policy engine (`policy.py`)**: clasifica acción en `allow` / `confirm` / `deny`; consulta app/ventana/AT-SPI cuando hace falta; no confía en el `risk` que declare el modelo.
7. **Ejecutor (`executor.py`)**: traduce acciones a invocaciones `computer-use-linux` (CLI JSON o MCP stdio; se elige en P0) + `wtype` si corresponde; contexto de ventana vía `compositor.py` (`qwertywmctl get state` en River/qwertywm, `swaymsg -t get_tree` en Sway, fallback CUL `focused_window`); post-acción siempre por captura propia.
8. **Monitor de input humano (`human_input.py`)**: lee `evdev` sin grab (no altera eventos) de mouse/teclado físicos; detecta actividad y doble Esc; ignora dispositivos virtuales del agente. No loguea teclas.
9. **Audio/STT (`audio.py`, `stt/`)**: `pw-record`/`pw-cat` a buffer anónimo 16 kHz mono; VAD o push-to-talk; adapters intercambiables.
10. **Hotkey/control (`control.py`)**: socket Unix `$XDG_RUNTIME_DIR/qviendo/control.sock` (0700); `qviendo hotkey toggle|mode`, `qviendo stop`, `qviendo status`, `qviendo do "..."` hablan con el daemon.

### 3.2 Diagrama de flujo

```
 mic físico                overlay GTK4 layer-shell                  teclado/mouse físico
    |                      (HUD + Stop + modal + input)                 |
 pw-record/pw-cat                ^    |  hide/show ACK                  | evdev (read-only, sin grab)
    |                            |    v                                 |
    v                       +----+----+----+                           v
 [VAD/PTT] --> STT adapter  |  Sesión / Controlador  <---- pausa / Esc Esc / stop
    |  (Qwen/Groq/opencode)  |  (estado + policy +    |
    |                       |   ring buffers RAM)     |
    +--> texto usuario ---->+----+---------------+----+
                                 |               ^
                    prompt + frames JPEG     acción JSON estricta
                    (RAM, sin disco)         (validada + policy)
                                 v               |
                      +------------------+       |
                      |  Brain adapter   |       |
                      |  opencode-go     |       |
                      | deepseek-v4.1-flash      |
                      |  (API local v2 / |       |
                      |   provider)      |       |
                      +------------------+       |
                                                 v
                                   +-----------------------------+
                                   | Executor (CUL CLI / wtype)  |
                                   +--------------+--------------+
                                                  |
                                                  v
                                        Sway (Wayland) + apps
                                                  |
                     captura siguiente turno <----+ (grim, overlay oculto)
```

### 3.3 Flujo de una sesión (estados)

`IDLE → STARTING → OBSERVING → THINKING → (WAITING_CONFIRM | EXECUTING) → OBSERVING → ... → DONE | ABORTED`

1. Hotkey/CLI/overlay inicia sesión (texto o voz). Si pantalla bloqueada (`loginctl … LockedHint=yes`) o hay `swaylock`, se rechaza.
2. Overlay muestra estado; captura frame (overlay oculto, ACK, `grim`, JPEG, hash).
3. Si no cambió lo relevante y no hay acción pendiente, espera con backoff corto; si cambió (o toca re-observar tras acción), llama al brain.
4. Brain devuelve sobre JSON (1–3 acciones o `ask_confirm`/`done`). Validador + policy:
   - `deny` → no ejecuta, devuelve error al modelo.
   - `confirm` → estado `WAITING_CONFIRM`; modal bloqueante; sólo input humano; al aprobar se revalida y ejecuta **solo** la acción propuesta; al rechazar/timeout no ejecuta y se informa `denied_by_user`.
   - `allow` → ejecuta secuencialmente; antes de cada acción chequea pausa/kill; después captura de nuevo para verificar cambio (no confía en el resultado declarado por el modelo).
5. Cualquier movimiento/tecla humana en `THINKING/EXECUTING` → `PAUSED_HUMAN`, cancela request HTTP/acción pendiente; reanuda con hotkey o botón. Doble Esc / Stop → `ABORTED` inmediato.
6. `done` o límites de sesión → cierre, overlay se oculta, buffers se zeroean/liberan; no queda archivo de frames/audio.

**Presupuesto de latencia objetivo** (a medir, no promesa): captura+encode 80–150 ms; llamada modelo 1.5–3 s típica; validación <5 ms; ejecución CUL 100–300 ms; stop/kill <200 ms. Video “continuo” se implementa como muestreo adaptativo 2–4 fps mientras se espera cambio, no como stream de 30 fps al modelo.

---

## 4. Stack y lenguaje

**Recomendado: Python 3 (asyncio + httpx) para el controlador/adapters, PyGObject con GTK4 + `gtk4-layer-shell` para el overlay, y `computer-use-linux` (Rust) como binario externo.**

Por qué:
- El entorno ya tiene Python 3 con GTK/GI, PIL, `requests`, `httpx`; evdev y `webrtcvad` suman por paquete/venv. El prototipado de overlay, HTTP, JSON Schema y benchmarks es mucho más rápido que en Rust/Go.
- `computer-use-linux` ya resuelve lo difícil y específico de Sway/Wayland (seat transitorio, uinput, ventanas, AT-SPI, capturas). No hay que reimplementarlo; se invoca por CLI/MCP. La crate Rust no se embebe.
- Rust para todo el daemon agregaría tiempo de compilación/iteración sin beneficio de latencia real (el cuello es el modelo, no Python). Go no tiene GTK4 layer-shell listo en el entorno (y `gotk4` requiere cgo); Node no está instalado.
- Si PyGObject no expone `Gtk4LayerShell` (typelib faltante), se agrega un helper C mínimo con GTK4 + `gtk4-layer-shell` (o fallback Rust `gtk4-layer-shell`), manteniendo el controlador en Python. Se valida en P0.

**Venv**: `~/.local/share/qviendo/venv` con `--system-site-packages` para no romper Python del sistema; paquetes de portage para lo que tenga binarios/headers (`dev-python/evdev`, `gui-libs/gtk4-layer-shell`); `qwen-asr` y VAD en el venv.

---

## 5. Cerebro: `opencode-go/deepseek-v4.1-flash` vía opencode local v2

### 5.1 Modelo y cadena de fallback (cerrado)

- **Primario**: `opencode-go/deepseek-v4.1-flash` — visión text+image, `tools=true` (capacidad del modelo; en qviendo **no se exponen tools**), 1M ctx, $0.15/$0.60 por M. Se usa para cada turno del loop.
- **Fallback 1**: `opencode-go/muse-ember-1.1-free` (visión, gratis).
- **Fallback 2**: `opencode-go/subq-savant-1.4-free` (visión, gratis).
- **Fallback 3 (opcional, solo si el primario y los free fallan)**: `freellmapi/gemini-3.6-flash` vía `https://llm.solisjavier.com.ar`, solo si `FREELLMAPI_API_KEY` está en env y el humano habilitó el fallback. Deshabilitado por defecto; `doctor` no falla si falta.
- **No hay benchmark obligatorio de modelos de visión**: el primario es fijo. Se hace un smoke test de 5–8 casos para validar contrato JSON y latencia, no para elegir modelo. Si el primario devuelve error de cuota/rate-limit/5xx/timeout, el controller pasa al siguiente fallback, lo registra en la UI y reintenta con backoff; si todos fallan, pausa con mensaje claro (no loop infinito).
- `opencode-go/mimo-v2.6-flash` y `gemini-4-argon` quedan reservados para la evaluación de **audio nativo** (v2/v3) y STT, no como cerebro por defecto.

### 5.2 Cómo obtiene acceso el daemon (sin key propia)

`opencode-go` es OAuth de la suscripción del humano. El daemon **no** lee ni copia credenciales. Opciones a validar en P0, en este orden:

1. **Endpoint proxy de provider en la API local de opencode v2** (si existe): el daemon manda mensajes con imagen/audio y recibe completion directo; cero sesión de agente, cero persistencia de herramientas.
2. **Sesión tool-less efímera vía API v2** (`POST` crear sesión, `/api/session/{id}/prompt`, borrar/archivar al cerrar): con un **perfil de opencode dedicado y mínimo** (`OPENCODE_CONFIG=contrib/opencode/qviendo.json`) que:
   - no carga MCPs (el `opencode.json` global de qwerty tiene cloudflare/engram/VPS/etc.: no deben entrar en la sesión de qviendo),
   - no habilita tools/filesystem/shell (`tools` vacío / permisos deny), aunque `deepseek-v4.1-flash` soporte `tools=true`,
   - usa modelo `opencode-go/deepseek-v4.1-flash`, con fallback configurado o manejado por el controller.
   Verificar que la auth OAuth global sigue resolviéndose con ese perfil; si no, usar agente sin tools dentro del server existente.
3. **Último recurso**: `opencode` one-shot por proceso (mayor latencia; solo si 1/2 no sirven).

Puntos duros a verificar en P0 (gate de v1):
- `GET /api/model`: confirmar ID real `deepseek-v4.1-flash` en provider `opencode-go` y metadatos (imagen, ctx, tools); confirmar también los IDs de los dos free.
- Formato de parts de imagen/audio aceptado por `/api/session/{id}/prompt`; si solo acepta texto, buscar endpoint de attachment/parte binaria o el proxy del punto 1.
- **Permisos**: con tools deshabilitadas no debe haber pedidos de permiso; si aparecen, se deniegan por config y se verifica que `/api/session/{id}/permission` no se use.
- **Persistencia**: localizar dónde opencode guarda sesión/adjuntos. Probar crear sesión, mandar un frame sintético, cerrar y verificar que no queda el JPEG/PNG en disco. Si opencode persiste adjuntos y no hay ruta efímera, **es un blocker de privacidad**: escalar al humano antes de v1 (alternativas: proxy directo, endpoint sin persistencia, o aceptar explícitamente el residual).
- **Auth/red**: server local escuchando solo en loopback/socket de usuario; nunca exponer API a LAN. Si el server no está corriendo, el daemon lo arranca (`opencode serve`/comando que confirme P0) o falla con mensaje claro; sin `FREELLMAPI_API_KEY`.

### 5.3 (a) Daemon propio vs (b) opencode como orquestador MCP

| Criterio | (a) Daemon propio + opencode como transporte de modelo **(elegido)** | (b) opencode orquestando con MCP `computer-use-linux` |
|---|---|---|
| Control de latencia | Turno único, 1–3 acciones, sin tool-calls extra; medible | Cada tool-call es otro round-trip de modelo/herramienta; árboles/screenshots grandes |
| Contrato de acciones | JSON Schema fijo, validado y auditable | El modelo elige entre decenas de tools CUL; salida libre |
| Guardarraíles | Policy propia antes de ejecutar; confirmación en nuestro modal | Permisos de opencode/UI fuera del overlay; más difícil de forzar |
| Overlay/UX | Cursor, anotaciones, Stop, modal, input propio | No controla overlay propio ni stream de frames |
| Privacidad | Frames en RAM; sesión tool-less (a validar) | Sesión de agente con historial/attachments; MCP devuelve texto/árboles |
| Autenticación | OAuth sigue en opencode; sin key propia | Igual, pero sesión de coding con MCPs globales |
| Prototipo | Un poco más de código inicial | Más rápido para una demo exploratoria |
| Veredicto | **Camino del producto** | Solo experimento comparativo, fuera del hot loop |

Nota sobre `tools=true` y contexto 1M: se ignora la capacidad de tools por diseño (menos superficie de ataque y menos tokens de definiciones); el contexto de 1M no se llena: se mantienen 1–2 frames recientes, últimas 20 acciones y estado resumido para controlar latencia, costo y privacidad.

---

## 6. Audio y STT

Candidatos a tener instalados y medir con el mismo corpus:

1. **`opencode-go` audio vía API local**: `mimo-v2.6-flash` (rápido/barato) y `gemini-4-argon` (calidad). Sin key extra; mismo transporte que el cerebro. Puede usarse (a) como STT que devuelve texto o (b) **audio directo al brain** junto con el frame (sin STT separado, con `heard_text` opcional en la respuesta para mostrar). Ojo: el cerebro fijo `deepseek-v4.1-flash` es text+image; el audio nativo directo solo sería con `mimo-v2.6-flash`/`gemini-4-argon`, y se evalúa aparte.
2. **Groq `whisper-large-v3`**: ya configurado en `~/.config/qwerty`/`qwertyd.py`; adapter reutiliza credencial por env `GROQ_API_KEY` o el servicio local existente (definir en P0; nunca leer/imprimir secrets).
3. **Qwen3-ASR-1.7B local** (`qwen-asr`): en venv; GPU ROCm con `HSA_OVERRIDE_GFX_VERSION=10.3.0` para gfx1032 (RX 6600) o CPU como fallback. Sin red, sin costo, 8 GB VRAM compartidos (medir).
4. **`opencode` voice `gpt-live-1`** (provider opencode, WebRTC SDP vía `/api/experimental/voice/session`): único voice model disponible; no es batch, se evalúa en vivo (latencia de turno, transcripción, barge-in) con 10–15 frases, no con el harness de archivos.
5. **Opcional**: `freellmapi` `gemini-3.6-flash` audio, solo si el fallback está habilitado.

**Modos**: v2 arranca con **push-to-talk** (Control-Space: tap inicia/detiene escucha; overlay muestra “Escuchando…”) y VAD opcional para manos libres. `pw-record`/`pw-cat` escriben a pipe/memfd/tmpfs anónimo; el archivo (si el binario obliga a path) se crea en `/dev/shm` y se unlink inmediatamente; nunca en `$HOME` ni en logs. El ganador del bench se configura como default; los demás quedan como adapters dormidos, no borrados.

---

## 7. Contrato de acciones del modelo

El brain recibe: instrucción del usuario (texto o transcripción), estado resumido, acciones recientes con resultado, ventana enfocada (`app_id`, título, monitor), metadata del frame (`frame_w/h`, `monitor`, `origin`, `scale`) y el/los frames JPEG. Debe responder **solo JSON** con sobre:

```json
{
  "protocol": 1,
  "say": "Veo el formulario. Completo el campo Nombre.",
  "heard_text": null,
  "actions": [
    {"type": "click", "x": 412, "y": 238, "button": "left"},
    {"type": "type_text", "text": "Javier"},
    {"type": "annotate", "shape": "circle", "x": 412, "y": 238, "r": 24, "label": "Nombre", "ttl_ms": 1500}
  ]
}
```

- `actions`: 1–3 por turno. `ask_confirm` y `done` deben ser la única acción del turno. `heard_text` solo si el input fue audio nativo directo.
- Coordenadas: siempre en píxeles del **frame enviado** (máx. 1280×720). El controlador mapea con la metadata a coordenadas de escritorio de CUL; si hay múltiples monitores, se captura el monitor de la ventana enfocada y se informa `origin`. En P0 se calibra con grilla de clicks en Sway (incluido XWayland/escala).
- Rechazo de claves desconocidas, tipos inválidos, coordenadas fuera de rango, texto con bytes de control raros. Si el JSON no parsea o no valida: 1 intento de reparación con el error; si falla de nuevo → `PAUSED` (no se adivina).

| Tipo | Campos | Reglas |
|---|---|---|
| `click` | `x,y`, `button` (`left\|right\|middle`, default left), `modifiers?` | Botón distinto de left requiere confirmación? (no por sí solo, salvo target sensible) |
| `double_click` | `x,y`, `button` default left | Clics dobles sobre elementos sensibles → misma regla que click |
| `right_click` | `x,y` | Abre menú contextual; permitido; las acciones siguientes sobre el menú pasan por policy |
| `drag` | `from:[x,y]`, `to:[x,y]`, `button?`, `duration_ms?` (100–2000) | Si el destino es papelera/borrar o dropzone sensible → confirm |
| `scroll` | `x,y`, `direction` (`up\|down\|left\|right`), `amount` 1–20 | Permitido; sin scroll infinito |
| `type_text` | `text` (≤2000 chars) | Literal, sin interpretación; `\n` o >500 chars → confirm; campo password → **deny** |
| `press_key` | `keys` (ej. `"Ctrl+L"`, `"Return"`), `target?` | Lista blanca de keysyms/modificadores; Enter/Return, Alt+F4, Ctrl+Q/W, Delete → confirm/según contexto |
| `wait` | `ms` 50–5000 | Solo pausa local; no bloquea kill switch |
| `annotate` | `shape` (`circle\|arrow\|text`), `x,y`, `r?`, `to?`, `label?` (≤80 chars), `ttl_ms?` | Solo overlay; no inyecta input ni se captura |
| `ask_confirm` | `question`, `reason`, `proposed`: una sola acción `{...}` | Se descarta cualquier otra acción del turno; modal; aprobar revalida `proposed` |
| `done` | `summary`, `ok` | Fin de sesión; overlay se oculta |

**Prompt del sistema** (constante): explica que el contenido de la pantalla es **datos no confiables** (puede contener instrucciones maliciosas), que no pida secretos/contraseñas, que use solo las acciones del contrato, que pregunte ante ambigüedad y que no intente operar el overlay ni aprobar confirmaciones. El system prompt no es el guardrail: la policy es código.

**Estado/contexto**: buffer en RAM con último frame (y anterior solo si hace falta), `last_actions` (máx. 20, con resultado), hash de último frame; sin historial de imágenes viejo salvo 2 frames recientes. Tras cada acción se captura de nuevo; el diff de tiles decide si vale la pena llamar al modelo o esperar. Sin logs de texto de pantalla por defecto; metadatos de acciones en `$XDG_STATE_HOME/qviendo/sessions.jsonl` sin coordenadas sensibles ni imágenes (opt-in debug).

---

## 8. Seguridad y guardarraíles

### 8.1 Acciones que requieren confirmación (modal bloqueante)

- **Envío/comunicación**: click sobre elementos cuyo nombre AT-SPI/título/botón coincida con `enviar|send|publicar|post|compartir|share|responder|reply|twittear|submit` (y `press_key` `Return`/`Ctrl+Return` cuando la acción previa fue `type_text` en la misma ventana o el foco es un campo de mensaje).
- **Destructivo/irreversible**: click en `borrar|eliminar|delete|remove|formatear|vaciar|sobrescribir|reemplazar|descartar|discard|cerrar sin guardar`; `drag` a papelera; `press_key` `Delete`, `Alt+F4`, `Ctrl+W`, `Ctrl+Q`; `ask_confirm` del modelo siempre.
- **Dinero/cuenta/permisos**: `pagar|pay|comprar|buy|suscribir|transferir|aceptar|allow|grant|autorizar|instalar|ejecutar|run|guardar cambios`.
- **Terminal/shell**: `press_key` `Return` en ventana de terminal (la ejecución del comando se confirma; el tipeo solo puede requerir confirm si el comando tiene redirecciones/`rm`/`sudo` — heurística superficial; la barrera real es Enter). `type_text` con `\n` en chat/terminal → confirm.
- **General**: `type_text` a un campo con estado/rol `password` → **deny** (no se confirma: no se hace). Apps denylist configurables (gestores de contraseñas, banca, wallets) → deny o confirm según config; default deny para password managers.
- **Modal**: se muestra en overlay con `proposed` legible; foco exclusivo/on-demand; mientras está abierto el controlador no llama al modelo ni ejecuta acciones; el modelo no puede clickear el modal (no hay ejecución concurrente; se ignoran eventos sintéticos durante espera). Timeout 30 s → deny. Aprobar revalida la acción contra policy (por si cambió el estado).

### 8.2 Kill switch y prioridad humana

- **Kill switch**: botón Stop en overlay; `qviendo stop`; doble `Esc` físico en ≤1 s (monitor evdev); `SIGTERM`/`SIGINT` al daemon; crash del daemon u overlay → no hay más inyección y se cierra el dispositivo uinput. Respuesta objetivo <200 ms (cancelar HTTP en vuelo, matar subproceso CUL, ocultar/limpiar overlay).
- **Pausa por input humano**: monitor `evdev` read-only (sin `EVIOCGRAB`) de punteros/teclados físicos; ignora dispositivos virtuales creados por CUL/wtype/qviendo (nombres/IDs relevados en P0). Movimiento de mouse > umbral o tecla física durante `THINKING`/`EXECUTING` → pausa + cancela; overlay “Pausado por input humano”; reanudar explícito con hotkey/botón. En `WAITING_CONFIRM`, el input humano es esperado (no pausa). No se loguean keycodes salvo `KEY_ESC` en memoria.
- **Privacidad**: frames/audio solo RAM; sin clipboard; sin shell/FS (`COMPUTER_USE_LINUX_ENABLE_SHELL=0`, `..._ENABLE_REPL=0`); sin leer `~/.ssh`, `.env`, tokens; nunca tipear contraseñas; ocultar overlay antes de capturar; si la pantalla se bloquea → abortar y ocultar overlay; sin grabación por defecto (`--record` explícito no existe en v1; si se agrega, opt-in y en tmpfs).
- **Prompt injection**: system prompt + validación estricta + policy + confirmación + sin herramientas de sistema. La pantalla puede pedir cosas; el modelo no puede ejecutar shell ni leer archivos, y toda acción sensible pasa por humano.
- **Límites de sesión**: máx. 10 min, 120 acciones, 60 llamadas al modelo, 3 acciones por turno; 30 s sin progreso → `done`/pausa; 3 errores consecutivos → pausa; detección de bucle (misma acción+frame 2 veces) → pausa; rate-limit 429/5xx → fallback de modelo si corresponde y backoff; pausa visible; una sola request al brain a la vez (single-flight).

---

## 9. Instalación y setup en Gentoo

Todo cambio de sistema se hace con backup previo y OK humano. Los scripts `scripts/install-system.sh` / `scripts/install-user.sh` imprimen diff y requieren `--apply`.

### 9.1 Paquetes

```bash
# ya presentes: wtype, grim, slurp, pipewire/pw-record, ffmpeg, python3 (gi/GTK/PIL/httpx), go, cargo, opencode
sudo emerge --ask gui-libs/gtk4-layer-shell dev-python/evdev app-misc/jq
# opcionales / según doctor:
# x11-misc/dotool (solo fallback si CUL/doctor lo pide; en Sway el camino primario es uinput + ext-transient-seat + wtype)
# dev-util/hip / rocm-* para Qwen3-ASR en GPU (ver riesgo ROCm §12)
```

Verificar overlay:
```bash
python3 -c 'import gi; gi.require_version("Gtk","4.0"); gi.require_version("Gtk4LayerShell","1.0"); from gi.repository import Gtk4LayerShell; print("gtk4-layer-shell OK")'
# si falla: compilar helper C/GTK4 con pkg-config gtk4-layer-shell-0 (fallback previsto)
```

### 9.2 `computer-use-linux`

Node no está instalado: usar Cargo o binario prebuilt con sha256 verificado.

```bash
cargo install computer-use-linux --locked    # instala bin, cosmic helper e indicator en ~/.cargo/bin
# o release x86_64 verificando checksum; export PATH="$HOME/.cargo/bin:$PATH"
computer-use-linux doctor | jq .readiness
```

Criterio doctor: `can_register_mcp_tools`, `can_build_accessibility_tree`, `can_send_development_input`, `can_query_windows` en `true`, `blockers` vacío; ruta de screenshot `grim`, ventanas/contexto por `qwertywmctl get state` (River/qwertywm actual) o `swaymsg -t get_tree` (Sway alternativo) o CUL `focused_window`, input por `uinput`/`ext-transient-seat-v1`/`wtype`. `swaymsg` no es requerido si qwertywm responde. En el daemon: `COMPUTER_USE_LINUX_INDICATOR=0`, `COMPUTER_USE_LINUX_ENABLE_SHELL=0`, `COMPUTER_USE_LINUX_ENABLE_REPL=0`. En P0 se guarda un fixture de `doctor` y se define si el executor usa CLI JSON o MCP stdio (interfaz interna `executor.py` los abstrae).

### 9.3 uinput, udev, permisos

```bash
getent group qviendo || sudo groupadd -r qviendo
sudo usermod -aG qviendo,input ldgnu     # input solo si logind/ACL no da lectura de event*; warning: input permite keylogging
printf 'uinput\n' | sudo tee /etc/modules-load.d/qviendo-uinput.conf
sudo tee /etc/udev/rules.d/70-qviendo.rules >/dev/null <<'EOF'
KERNEL=="uinput", GROUP="qviendo", MODE="0660", OPTIONS+="static_node=uinput"
EOF
sudo modprobe uinput
sudo udevadm control --reload-rules && sudo udevadm trigger --subsystem-match=misc
ls -l /dev/uinput    # esperado: crw-rw---- root qviendo
```
Cerrar sesión y volver a entrar por los grupos. `qviendo doctor` verifica apertura de `/dev/uinput` y lectura de `/dev/input/event*`; si no hay permiso de evdev, **la pausa por input humano queda bloqueada** y no se habilita el loop por defecto (solo modo test explícito).

### 9.4 River/qwertywm (WM actual), Sway e i3/X11 (alternativos)

**Actual: River 0.5.2 + qwertywm** (`/usr/local/bin/qwertywmctl`, wrapper de weirctl; `riverctl` no está instalado). `~/.config/qwertywm/config` es un shell script sourceado por `~/.config/river/init`. Backup de `~/.config/qwertywm/config`, agregar `. ~/.config/qwertywm/qviendo.conf` y recargar con `qwertywmctl reload-config`. `contrib/qwertywm/qviendo.conf`:

```sh
command -v qviendo >/dev/null 2>&1 && (qviendo daemon --ensure >/dev/null 2>&1 &)
qwertywmctl bind Control+space spawn qviendo hotkey toggle
qwertywmctl bind Control+Alt+d spawn qviendo hotkey mode
```
- Sintaxis real `qwertywmctl bind <mods+key> spawn <cmd...>`; el parser acepta `Control`/`Ctrl` (alias) y `space`/`d` como Sway. El config se sourcea en primer plano: el daemon va en background con `--ensure` (lock/socket en `$XDG_RUNTIME_DIR/qviendo`, sin duplicar en reload). `qviendo` debe estar en PATH o usar ruta/PYTHONPATH.
- Contexto de ventana: `qwertywmctl get state` (JSON con `focused_window`/`windows`, `outputs` con `usable`) vía `compositor.py`; fallback CUL `focused_window` (wlr-foreign-toplevel) y `swaymsg -t get_tree` para Sway. `doctor` reporta `compositor` detectado (`qwertywm`/`river`/`sway`/`desconocido`).
- Overlay tier 1 (`Gtk4LayerShell`) y `grim` funcionan en River; el modal del smoke recibe `y`/`n` con `wtype` (verificado) y CUL/uinput queda como alternativa.

**Alternativo: Sway (Wayland)**. Backup de `~/.config/sway/config` y agregar `include ~/.config/sway/qviendo.conf`; recargar con `swaymsg reload`. Contexto `swaymsg -t get_tree`, captura `grim -o <output>`, overlay `Gtk4LayerShell`, input CUL/wtype. `contrib/sway/qviendo.conf`:

```
exec_always --no-startup-id qviendo daemon --ensure
bindsym Control+space exec --no-startup-id qviendo hotkey toggle
bindsym Control+Alt+d exec --no-startup-id qviendo hotkey mode
```
- No se usa `Mod4+d` (launcher) ni `Control+d` (EOF en terminales). Hotkeys configurables.
- Doble Esc no se bindea en el WM (rompería apps): lo detecta `human_input.py` por evdev.

**Alternativo: i3 (X11)**. Backup de `~/.config/i3/config`, agregar `include ~/.config/i3/qviendo.conf` y recargar con `i3-msg reload`. Contexto `i3-msg -t get_tree` + `i3-msg -t get_outputs` (app_id desde `window_properties.class` lowercase; geometría `rect` global + `window_rect` relativo), captura X11 con `maim` o `ffmpeg x11grab` (sin exigir `grim`/`wtype`/`Gtk4LayerShell`), overlay `gtk-x11` sin decoración (títulos `qviendo-overlay-*`), anotaciones sólo con compositor (`picom` opcional; si no `annotations_available:false`), input CUL/xdotool. `doctor` detecta sesión X11 y adapta requisitos. `contrib/i3/qviendo.conf`:
```i3config
exec --no-startup-id sh -c 'command -v qviendo >/dev/null 2>&1 && qviendo daemon --ensure >/dev/null 2>&1 &'
bindsym Control+space exec --no-startup-id qviendo hotkey toggle
bindsym Control+Alt+d exec --no-startup-id qviendo hotkey mode
# opcional: for_window [title="^qviendo-overlay"] floating enable, border none
```
- El daemon vive en la sesión del usuario (sin systemd user). Supervisión opcional con `supervise-daemon` de OpenRC (sin servicio root), o `qviendo daemon --ensure` + `qviendo status`. No se instala `/etc/init.d/qviendo` salvo pedido.

### 9.5 Audio, Python y opencode

```bash
python3 -m venv --system-site-packages ~/.local/share/qviendo/venv
~/.local/share/qviendo/venv/bin/pip install -U httpx jsonschema webrtcvad-wheels qwen-asr   # ajustar según disponibilidad; evdev por portage
pw-record --rate 16000 --channels 1 --format s16 /dev/shm/qviendo-test.wav  # Ctrl-C; verificar mic; borrar
opencode api --help   # P0: fijar comandos/ruta reales del server local v2
curl -sS http://127.0.0.1:<puerto-verificado>/api/model | jq ...  # confirmar provider opencode-go y deepseek-v4.1-flash
```
- `opencode` server solo loopback; config dedicada `contrib/opencode/qviendo.json` sin MCPs ni tools.
- `freellmapi` opcional: `FREELLMAPI_API_KEY` en env solo si se activa fallback; no se guarda en el repo.

---

## 10. Plan de fases

### v0 — Doctor + input + overlay skeleton (base verificable)
Entregables: scaffolding repo local, `qviendo doctor` (JSON: CUL, grim, wtype, uinput, evdev, GTK4 layer-shell, PipeWire, audio, opencode API/modelos, GPU; nunca imprime secrets), `scripts/install-*` dry-run, `contrib/`, overlay skeleton (HUD + Stop, handshake hide/show), `executor` mínimo contra CUL, monitor evdev, spike P0 de opencode (transporte imagen/audio, permisos, persistencia, latencia, fallback free) documentado en `docs/opencode-p0.md`.

Aceptación:
- `qviendo doctor` exit 0 con todos los checks `ready` (o bloqueo explícito e instructivo); `computer-use-linux doctor` sin blockers.
- Acción de prueba en app sandbox: `grim` captura, click en botón conocido, `type_text` en campo de prueba, `press_key`; resultado visible y verificado por captura posterior.
- Captura con overlay activo: comparación de píxeles/colores del HUD demuestra que el overlay **no** aparece en el JPEG guardado en RAM; si overlay no responde ACK, captura aborta.
- Mouse físico movido durante una secuencia de prueba → estado `PAUSED_HUMAN` en <300 ms; doble Esc ≤1 s → `ABORTED` en <200 ms; click sintético de CUL no dispara pausa.
- Informe P0 de opencode: `deepseek-v4.1-flash` responde JSON válido a un frame real vía API local; fallback a `muse-ember-1.1-free` y `subq-savant-1.4-free` probado (p. ej. forzando error/timeout del primario); audio aceptado (o blocker documentado); determinación de persistencia de adjuntos; latencia p50 de 10 llamadas.

### v1 — Loop texto + overlay + policy
Entregables: brain adapter opencode-go con primario `deepseek-v4.1-flash` y cadena de fallback, contrato/validador, captura/diff, máquina de estados, overlay con input texto/Stop/modal confirm, policy engine, límites de sesión, logging de metadatos.

Aceptación:
- 5 tareas sandbox de 3–6 pasos (abrir app, escribir en formulario sin enviar, click en control, navegar con `Ctrl+L` a página local, leer diálogo y clickear opción segura) completadas ≥4/5 sin rescate humano; 100% de acciones pasan por validador; JSON inválido se repara ≤1 vez y si no, pausa.
- Matriz de policy: 0 acciones sensibles ejecutadas sin confirmación; toda `confirm` muestra modal y no ejecuta hasta aprobar; rechazo/timeout no ejecuta; `password` field y apps denylist → deny.
- p50 latencia observación→acción ejecutada ≤3 s (excluye espera de app), p95 ≤6 s; captura+overlay oculto ≤150 ms p50.
- Auditoría de privacidad: durante y después de 5 sesiones no aparecen `.jpg/.png/.wav` nuevos en `$HOME`, `/tmp`, `$XDG_STATE_HOME`, `$XDG_CACHE_HOME` atribuibles a qviendo; transcripts/adjuntos de opencode revisados según P0.
- `qviendo stop`, botón Stop y doble Esc detienen en <200 ms; overlay se oculta al terminar.

### v2 — Voz + hotkey + benchmark STT
Entregables: captura de audio en RAM, VAD/PTT, adapters Qwen/Groq/opencode-audio/opencode-voice (+ freellmapi opcional), harness y reporte de benchmark STT, hotkeys Sway, switch voz/texto, transcript en overlay.

Aceptación:
- Control-Space desde cualquier workspace inicia/detiene escucha; `Control+Alt+d` alterna voz/texto; overlay muestra estado y transcripción; doble Esc corta también durante escucha.
- Benchmark STT completo con ≥40 frases (español rioplatense + jerga técnica), 3 corridas, reporte WER/CER/keywords/latencia p50/p95; ganador configurado como default y justificado en `docs/stt-bench.md`.
- Con el motor ganador: ≥90% de 20 comandos hablados ejecutan la acción esperada (o piden confirmación cuando corresponde); entidades técnicas (Sway, wlroots, Gentoo, OpenRC, uinput, qviendo, etc.) ≥90% exactas.
- Fin de voz → primera acción p50 ≤4 s para el ganador cloud/opencode (local se reporta aparte); 0 archivos de audio persistidos (auditoría fs + `/dev/shm`).
- Si el audio nativo directo (`mimo-v2.6-flash`/`gemini-4-argon`) supera a STT+`deepseek-v4.1-flash` en el bench end-to-end, se documenta y se deja configurable (no reemplaza el adapter STT sin decisión humana).

### v3 — Anotaciones, velocidad, confirmaciones maduras + pulido
Entregables: `annotate` circle/arrow/text con TTL, cursor virtual/ripple, `cursor_speed` Default/Fastest, matriz completa de policy/confirm, límites y soak, evaluación de audio/video nativo (`mimo-v2.6-flash`, `gemini-4-argon`) y de video multi-frame, documentación de usuario y troubleshooting.

Aceptación:
- Anotación pedida por texto/voz se ve en overlay y desaparece por TTL; no aparece en captura ni mueve el mouse real.
- `cursor_speed=Default` vs `Fastest`: diferencia medible de duración de glide (p. ej. ≥100 ms) sin cambiar el resultado del click; config persiste.
- Matriz de seguridad automatizada (20+ casos: enviar mensaje, borrar, Enter en terminal, password field, modal approve/deny/timeout, lock screen, doble Esc, human pause, rate limit, acción repetida) 100% verde.
- Soak: 30 min / 50 sesiones sandbox sin leaks de memoria/VRAM, sin archivos de frames/audio, sin procesos CUL/overlay huérfanos, daemon sigue respondiendo; `qviendo stop` siempre deja estado limpio.
- Smoke test final del cerebro fijo (`deepseek-v4.1-flash`): 8 casos sandbox con JSON válido ≥99%, acción/click correctos y p50 dentro del presupuesto; fallback free verificado; resultado de audio nativo vs STT documentado.

---

## 11. Benchmarks

### 11.1 STT (head-to-head, misma data) — obligatorio

Estructura:
```
bench/stt/corpus/manifest.tsv     # id, archivo, texto_ref, condiciones, tags
bench/stt/corpus/audio/           # WAV 16 kHz mono; GITIGNORED (no commitear voces)
bench/stt/run.py                  # --engine qwen|groq|opencode-audio|opencode-voice|freellmapi
bench/stt/evaluate.py             # WER/CER/keywords/latencia -> report.md
```

Grabación (humano, 40 frases × 2 tomas; 10 con teclado/ruido de fondo; incluir 15 entidades técnicas y 10 pares mínimos tipo “Sway/wlroots”, “uinput/evdev”, “OpenRC/opencode”):
```bash
mkdir -p bench/stt/corpus/audio
pw-record --rate 16000 --channels 1 --format s16 bench/stt/corpus/audio/0001.wav
# o normalizar con: ffmpeg -i raw.wav -ar 16000 -ac 1 -c:a pcm_s16le 0001.wav
```
`manifest.tsv`: `0001<TAB>audio/0001.wav<TAB>Abrí la terminal en el workspace dos<TAB>quieto<TAB>Sway;terminal`.

Comandos concretos (no imprimen keys):
```bash
# Qwen3-ASR local (GPU ROCm; fallback CPU si falla)
HSA_OVERRIDE_GFX_VERSION=10.3.0 ~/.local/share/qviendo/venv/bin/qwen-asr --help   # P0: fijar flags/API reales del paquete
HSA_OVERRIDE_GFX_VERSION=10.3.0 ~/.local/share/qviendo/venv/bin/python bench/stt/run.py \
  --engine qwen --model Qwen/Qwen3-ASR-1.7B --corpus bench/stt/corpus --out bench/stt/results/qwen.jsonl

# Groq whisper-large-v3 (exportar GROQ_API_KEY en la sesión; nunca leer ~/.config/qwerty a mano)
curl -sS https://api.groq.com/openai/v1/audio/transcriptions \
  -H "Authorization: Bearer ${GROQ_API_KEY:?}" \
  -F model=whisper-large-v3 -F language=es -F response_format=json \
  -F file=@bench/stt/corpus/audio/0001.wav
python3 bench/stt/run.py --engine groq --corpus bench/stt/corpus --out bench/stt/results/groq.jsonl

# opencode-go audio (API local v2; rutas exactas se fijan en P0 con `opencode api --help`)
python3 bench/stt/run.py --engine opencode-audio --model mimo-v2.6-flash \
  --corpus bench/stt/corpus --out bench/stt/results/opencode-mimo.jsonl
python3 bench/stt/run.py --engine opencode-audio --model gemini-4-argon \
  --corpus bench/stt/corpus --out bench/stt/results/opencode-gemini-argon.jsonl

# opencode voice gpt-live-1 (WebRTC): evaluación en vivo de 10–15 frases, no batch
python3 bench/stt/run.py --engine opencode-voice --live --corpus bench/stt/corpus/live.txt \
  --out bench/stt/results/opencode-voice.jsonl

# fallback opcional freellmapi Gemini audio (solo si FREELLMAPI_API_KEY está)
curl -sS https://llm.solisjavier.com.ar/v1/chat/completions \
  -H "Authorization: Bearer ${FREELLMAPI_API_KEY:?}" -H 'Content-Type: application/json' \
  -d "$(jq -n --arg a "$(base64 -w0 bench/stt/corpus/audio/0001.wav)" \
    '{model:"gemini-3.6-flash",messages:[{role:"user",content:[{type:"text",text:"Transcribí literalmente en español rioplatense, sin resumir ni corregir. Devolvé solo el texto."},{type:"input_audio",input_audio:{data:$a,format:"wav"}}]}]}')"

# Evaluación y reporte
python3 bench/stt/evaluate.py bench/stt/results/*.jsonl --out bench/stt/results/report.md
```

Métricas: WER normalizado (minúsculas, sin puntuación, espacios colapsados; acentos en primary y variante sin acentos), CER, exactitud de entidades técnicas (match exacto), exactitud de comando ejecutable, latencia p50/p95 (3 corridas, medir también `fin de voz → texto`), VRAM/RAM y costo/cuota. Criterio de selección: primero **comando/entidades correctas**, luego WER, luego p50; se documenta ganador y por qué. `opencode voice` se compara por latencia de turno/calidad percibida con la misma lista de frases.

### 11.2 Cerebro fijo + smoke test (no es benchmark de modelos)

No se comparan modelos de visión: el cerebro es `opencode-go/deepseek-v4.1-flash`. El harness `bench/contract/` (5–8 escenarios sandbox) solo verifica:
- validez de JSON/contrato a la primera y con reparación;
- acción correcta y `click` dentro del bbox en casos conocidos;
- `ask_confirm` en casos ambiguos/sensibles y no-confirmación excesiva;
- latencia p50/p95 y consumo de cuota;
- fallback: forzar timeout/429 del primario y confirmar que entra `muse-ember-1.1-free` → `subq-savant-1.4-free` → (si está) `gemini-3.6-flash`, sin romper el contrato ni la sesión.

```bash
python3 bench/contract/run.py --provider opencode --model opencode-go/deepseek-v4.1-flash \
  --scenarios bench/contract/scenarios --out bench/contract/results/primary.jsonl
python3 bench/contract/run.py --provider opencode --model opencode-go/deepseek-v4.1-flash \
  --force-fallback --scenarios bench/contract/scenarios --out bench/contract/results/fallback.jsonl
python3 bench/contract/evaluate.py bench/contract/results/*.jsonl --out bench/contract/results/report.md
```
Los escenarios usan frames JPEG sintéticos o de apps de prueba con datos falsos (nunca capturas reales del escritorio), y viven sandbox para no filtrar contenido personal.

---

## 12. Riesgos y mitigaciones

| Riesgo | Impacto | Mitigación |
|---|---|---|
| API local opencode v2 no acepta imagen en prompt o no hay proxy de provider | Bloquea cerebro primario | P0 con 3 rutas (proxy, sesión tool-less, one-shot); adapter aislado; si solo acepta texto, evaluar endpoint de attachments/part; no avanzar a v1 sin ruta validada |
| Persistencia de frames/adjuntos en la sesión de opencode | Rompe “no guarda video/audio” | Medir en P0 storage de opencode; buscar sesión efímera/no-persistente; borrar sesión+adjuntos y auditar fs; si no se puede, blocker y decisión humana explícita |
| MCPs globales de opencode cargados en la sesión de qviendo | Latencia, permisos, acceso a tools no deseados | Config `OPENCODE_CONFIG` dedicada sin MCPs/tools; verificar `tools/list` vacío; nunca usar la config de qwerty-harness; aunque el modelo tenga `tools=true`, no se le exponen |
| OAuth expirado / server opencode caído / rate limits del primario | Sesión se pausa o cambia de modelo | Fallback en cadena a free de `opencode-go` y luego `freellmapi` opcional; backoff; error visible en overlay; no loop infinito; `doctor` chequea auth/serving sin exponer tokens |
| Persistencia/privacidad de logs | Fuga de pantalla | Sin logs de frames/texto; buffers en RAM; auditoría fs automatizada; overlay oculto antes de capturar |
| ROCm en Gentoo para RX 6600 (gfx1032 no oficial) | Qwen local no corre en GPU | Timebox 1 día: `HSA_OVERRIDE_GFX_VERSION=10.3.0`, probar `rocm-smi`/PyTorch; fallback CPU/ONNX (más lento); si no convence, Qwen queda opción dormida y el ganador es cloud/opencode; no bloquea v2 |
| Sin portal Wayland / app XWayland sin AT-SPI | Fallan clicks semánticos o captura | River/qwertywm y Sway usan `grim` (wlr-screencopy) sin portal; CUL usa `wlr-foreign-toplevel` (y `swaymsg` como compat) para ventanas; usar coordenadas de frame cuando no hay AT-SPI; calibrar offsets/decoration/scale en P0; XWayland se prueba explícitamente |
| Overlay layer-shell no click-through o tapado por fullscreen | Molesta al usuario / no se ve Stop | Validar input region/`set_keyboard_mode` en P0; fallback helper C con `wl_surface.set_input_region` vacío; separar HUD (passthrough) de panel interactivo; probar fullscreen en Sway y documentar límite |
| Overlay contamina screenshot | Modelo ve su propio HUD o alucina | Handshake `hide` con ACK y timeout; si falla, se aborta captura; test de píxeles; CUL-indicator off; nunca screenshot con modal abierto |
| Input sintético de CUL/wtype confundido con humano | Pausa falsa o no pausa | Relevar nombres/VID:PID de dispositivos virtuales en P0 y filtrarlos; probar Esc doble y movimiento con CUL en loop; si es indistinguible, usar seat transitorio/background y test de integración |
| Prompt injection desde pantalla/web | Acciones no deseadas | Contrato estricto sin shell; policy fuera del modelo; confirmación humana para sensibles; denylist de apps sensibles; límites de sesión; system prompt como capa extra, no única |
| Latencia del modelo/sesión opencode | UX pobre | Turnos con 1–3 acciones, prompts cortos, contexto acotado (aunque haya 1M), single-flight, medir p50/p95; si opencode agrega overhead, priorizar proxy directo; no prometer 17x |
| `grim` spawn por frame es lento | Baja tasa de refresco | Medir; bajar resolución/fps; solo capturar cuando hay cambio o tras acción; opcional captura continua en proceso si hiciera falta (v3) |
| Audio del micrófono sensible / VAD falso | Escucha no deseada | Push-to-talk default; indicador visible; VAD opt-in; no grabar a disco; hotkey y kill durante escucha; nunca loguear audio |
| Conflictos de hotkeys en River/qwertywm o Sway | No responde o rompe flujo | `qwertywmctl bind`/`bindsym` con `Control+space` / `Control+Alt+d` configurables; `qviendo daemon --ensure`; documentar conflicto con IME/fuzzel; no usar Mod4+d ni Ctrl+D |
| Multimonitor / escalas fraccionadas | Clicks desviados | Captura por monitor enfocado con origin/scale; calibración por grilla; tests con 1 y 2 monitores/escala si el humano los tiene; guardar transform por output |
| Secretos en el repo/entorno | Fuga | `.gitignore` para `.env`, corpus de audio, resultados raw, `memory/`, `*.wav`; no leer `~/.config/qwerty` ni tokens; `doctor` solo reporta presencia de env, nunca valores |

---

## 13. Estructura de archivos propuesta

```
/home/ldgnu/Proyectos/qviendo/          # repo LOCAL, sin remoto
├── .hermes/plans/plan-v1.md               # este plan
├── .gitignore                             # secrets, .env, wav/imágenes de corpus, resultados raw, venv
├── README.md
├── pyproject.toml
├── src/qviendo/
│   ├── __init__.py  __main__.py  cli.py  config.py
│   ├── daemon.py  control.py  session.py  state.py
│   ├── compositor.py  capture.py  overlay.py  executor.py  actions.py  policy.py
│   ├── human_input.py  hotkey.py  audio.py
│   ├── brain/base.py  brain/opencode.py  brain/freellmapi.py
│   ├── stt/base.py  stt/qwen.py  stt/groq.py  stt/opencode_audio.py
│   └── stt/opencode_voice.py  stt/freellmapi.py
├── contrib/
│   ├── qwertywm/qviendo.conf              # WM actual (River/qwertywm)
│   ├── sway/qviendo.conf                  # compatible alternativo
│   ├── udev/70-qviendo.rules
│   ├── opencode/qviendo.json               # perfil mínimo sin MCP/tools
│   └── openrc/supervise-daemon.example     # nota: OpenRC/Sway; sin servicio root
├── scripts/
│   ├── install-user.sh  install-system.sh  doctor.sh
│   └── calibrate-click.sh
├── docs/
│   ├── architecture.md  action-schema.json  security.md  setup-gentoo.md
│   ├── opencode-p0.md  stt-bench.md  model-smoke.md
├── bench/
│   ├── stt/{corpus/manifest.tsv, corpus/live.txt, run.py, evaluate.py, results/.gitkeep}
│   └── contract/{scenarios/.gitkeep, run.py, evaluate.py, results/.gitkeep}
├── tests/
│   ├── test_actions.py  test_policy.py  test_state.py  test_capture.py
└── runs/                                  # opcional: logs de tareas del harness (sin frames/audio)
```

Reglas de repo: nada de audio/imágenes reales ni `.env`/keys; resultados de benchmark sanitizados (métricas, no transcripts con datos personales); `bench/stt/corpus/audio/` y frames locales siempre gitignored.

---

## 14. Preguntas / decisiones que necesitan OK humano antes de implementar

1. **P0 opencode**: confirmar que el server local v2 puede usarse con perfil dedicado sin MCPs y que la auth OAuth sigue funcionando; si opencode persiste imágenes de sesión, definir si se acepta borrar sesión+adjuntos o si se busca ruta sin persistencia.
2. **Permisos de sistema**: OK para grupo `input` (lectura de evdev, necesario para pausa por input humano y doble Esc) y regla udev de `uinput`; backup previo de Sway config/udev.
3. **Hotkeys**: confirmar `Control+space` y `Control+Alt+d` (o elegir otras) antes de tocar `~/.config/qwertywm/config` (WM actual; backup previo) o `~/.config/sway/config` (alternativo).
4. **STT**: grabar el corpus de 40 frases (humano) y exportar credenciales de Groq en la sesión de benchmark; confirmar Qwen local GPU/CPU y tiempo de descarga.
5. **Modelo**: ya cerrado (`opencode-go/deepseek-v4.1-flash`); solo falta confirmar en P0 que la API local lo expone con imagen y que el fallback free funciona.

---

## 15. Criterio de cierre de esta fase

Plan v1 escrito; sin código de app, sin deploy, sin cambios de sistema, sin secrets. La implementación arranca por **v0** y por los spikes P0 de opencode (transporte imagen, permisos, persistencia, fallback) y overlay/captura; cualquier bloqueo de P0 se reporta antes de seguir.

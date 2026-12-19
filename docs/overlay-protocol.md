# Protocolo del socket de overlay (`overlay.sock`)

## Estética Hex (tema oscuro)

El overlay usa un tema inspirado en Hex 3.5.2 (`src/qviendo/theme.py`): fondo
`#161616`, deep `#080808`, hover/selección `#2e2e2e`, bordes `#282828`, botones
`#242424`, texto `#fafafa`/`#b7b7b7`/`#808080`, acento verde `#6bd586` y alerta
discreta `#d97772`; tipografía `Inter, Cantarell, "DejaVu Sans", sans-serif`,
esquinas 12px. Ventanas transparentes (layer-shell) con cards redondeadas; HUD
compacta con punto de estado (verde activo/escuchando/transcribiendo, gris
IDLE), panel oscuro con entry `#080808` y borde foco verde, modal oscuro con
Aprobar verde y Denegar `#242424`, aviso de pausa `#242424`/`#b7b7b7`, y
anotaciones verdes `#6bd586` con label box oscuro. El CSS se aplica una vez por
display y pisa el tema GTK por defecto.

Socket Unix `AF_UNIX`/`SOCK_STREAM` en `$XDG_RUNTIME_DIR/qviendo/overlay.sock`
(override: `QVIENDO_OVERLAY_SOCK` o `qviendo overlay --socket`), permisos `0600`.
Mensajes: **una línea por mensaje** (`\n`). Las respuestas son una línea.

## Comandos legacy (texto plano, compatibles con v0/v1a)

| Comando | Respuesta | Uso |
|---|---|---|
| `ping` | `PONG` | Liveness del overlay |
| `hide <seq>` | `ACK <seq>` / `ERR hide_timeout <seq>` | Handshake de captura: oculta HUD/panel/modal/anotaciones y hace sync del display antes del ACK |
| `show` | `OK` / `ERR show_timeout` | Restaura superficies visibles (HUD, panel, modal activo, anotaciones vigentes) |
| `status` | JSON de estado del overlay | `{"status","state","mode","hidden","backend","layer_shell","annotations_available","annotations","confirm_active","listening","panel_open"}` |

`capture.py` exige `ACK <seq>`: si no llega, la captura se aborta y **no** se
invoca `grim`. Si falla `ACK`/`show`, el error es `OverlayHandshakeError`.

## Comandos JSON (una línea JSON por mensaje)

Todas las respuestas JSON tienen forma `{"reply": "...", ...}`. Los errores
devuelven `{"reply": "error", "error": "..."}`.

### `confirm` (modal bloqueante)

Request:

```json
{"cmd":"confirm","id":"c_123","question":"¿Enviar el mensaje?","reason":"sensitive keyword","proposed":{"type":"click","x":10,"y":20},"timeout_s":30}
```

Response (se envía al resolverse; el overlay no ejecuta nada):

```json
{"reply":"confirm_result","id":"c_123","decision":"approve"}
```

`decision` ∈ `approve` | `deny` | `timeout`. El modal muestra `question`,
`reason`, la acción propuesta legible y una cuenta regresiva; al expirar
`timeout_s` devuelve `timeout` (el daemon lo trata como deny). Si el cliente
cierra la conexión (stop/doble Esc/cancel), el modal se cierra y no se aprueba.
Mientras hay un confirm activo no se acepta otro (responde `deny`).

### `state` (HUD)

```json
{"cmd":"state","state":"THINKING","reason":null,"say":"Veo el formulario","active_model":"opencode-go/deepseek-v4.1-flash","instruction":"completar campo","actions":1,"model_calls":2,"run_mode":"drive","capture_mode":"output","mode":"voice","listening":false,"transcribing":false,"transcript":""}
```

Respuesta: `{"reply":"ok"}`. Campos opcionales; `mode` ∈ `text|voice`,
`listening`/`transcribing` booleanos y `transcript` (breve, máx 2000 chars) son
solo estado en memoria (no se persisten en `sessions.jsonl`). El overlay también
consulta `status` del daemon por el socket de control cada ~350 ms y refleja
esos campos.

### `notify`

```json
{"cmd":"notify","kind":"paused_human"}
```

Respuesta: `{"reply":"ok"}`. Muestra un aviso breve en HUD/panel. También se
acepta texto plano `notify <tipo>` → `OK`.

### `annotate`

```json
{"cmd":"annotate","annotation":{"type":"annotate","shape":"circle","x":100,"y":80,"r":24,"label":"campo","ttl_ms":1500},"frame_width":1280,"frame_height":720}
```

Respuesta: `{"reply":"ok"}`. `shape` ∈ `circle|arrow|text`; `arrow` usa `to:[x,y]`;
`text` usa `label`. Si se envían `frame_width x frame_height`, las coordenadas se
escalan al tamaño de la superficie; si son `null`/omitidos (uso actual de qviendo,
que ya mapea las coords a píxeles globales del escritorio con
`_scale_action_to_desktop`), se dibujan directo en píxeles de pantalla sin doble
escalado. La anotación se dibuja sólo en overlay (nunca mueve
el mouse real) y desaparece sola al cumplirse `ttl_ms` (100..30000 ms).

### `clear`

```json
{"cmd":"clear"}
```

Respuesta: `{"reply":"ok"}`. Borra todas las anotaciones. También se acepta texto
plano `clear` → `OK`.

### `show_panel` / `hide_panel`

```json
{"cmd":"show_panel"}
{"cmd":"hide_panel"}
```

Respuesta: `{"reply":"ok"}`. `show_panel` muestra HUD/panel y enfoca el entry de
texto (usado por `hotkey toggle` en modo texto); `hide_panel` oculta el panel
dejando el HUD visible. El segundo `toggle` en modo texto alterna a `hide_panel`.

### `hide_ui`

```json
{"cmd":"hide_ui"}
```

Respuesta: `{"reply":"ok"}`. Oculta HUD/panel/modal pero **mantiene** las
anotaciones visibles hasta su TTL. Lo usa el final de `--dry-run`/`--guide`
para que el preview no desaparezca al instante; `stop()`/`clear` sí limpian todo.

## Cliente (`OverlayClient`)

- `ping()`, `hide(seq)`, `show()` — handshake legacy.
- `state(**fields)`, `notify(kind)`, `annotate(action, frame_width=, frame_height=)`, `clear()`.
- `request_confirm(id, question, reason, proposed, timeout=30, cancel_event=None)`
  devuelve `approve|deny|timeout` esperando en cortes ≤50 ms para respetar
  cancel/stop/timeout.

## Cableado con el daemon

`Daemon._confirm_cb` usa el modal del overlay si `ping` responde; si el modal
falla tras seleccionarlo, falla cerrado (deny). Si no hay overlay, mantiene el
fallback por socket de control (`qviendo confirm approve|deny`, `status`
expone `pending_confirm`). `stop` y doble Esc setean el evento de cancelación y
cortan la espera en ≤50 ms. El panel de texto/Stop habla con el daemon por el
socket de control (`do`/`stop`). Escape no está ligado en el panel para no
interferir con el doble Esc global del monitor evdev.

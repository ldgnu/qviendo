# Spike P0 — OpenCode local v2 (resultados reales)

> **Actualización v1a (ver `docs/opencode-privacy.md`)**: la solución vigente usa un
> data dir privado (`~/.local/share/qviendo/opencode-data`) con credenciales importadas
> vía `opencode auth export/import --standalone`, y cleanup `DELETE` + `wal_checkpoint(TRUNCATE)`
> + `VACUUM` por turno. `--tmpfs` quedó solo como probe histórico y la cadena de fallback
> default excluye `muse-ember-1.1-free` (`deepseek-v4.1-flash` → `subq-savant-1.4-free` →
> `freellmapi/gemini-3.6-flash` opcional). El resto de este documento es evidencia del spike P0.

- Fecha de ejecución (UTC): ver `started_at`/`finished_at` del reporte; corrida final `2026-12-15` UTC (`PYTHONPATH=src python3 scripts/p0_opencode.py --calls 10`).
- OpenCode `v2.3.2`; server dedicado loopback en puerto efímero, `OPENCODE_PASSWORD` efímero (no impreso), perfil `OPENCODE_CONFIG=contrib/opencode/qviendo.json` + `OPENCODE_CONFIG_DIR=contrib/opencode` (`opencode.json` es symlink relativo a `qviendo.json`).
- Modelo primario: `opencode-go/deepseek-v4.1-flash`.
- Imagen sintética PIL 640×360 (círculo rojo, cuadrado azul, botón verde `Continuar`, texto `QVIENDO P0 <marker>` + chunk `tEXt`). **Nunca** se usó captura real.
- Audio sintético: WAV 16 kHz mono 16-bit, 1.5 s, tono 440 Hz con fade in/out.
- El script imprime JSON y borra todas sus sesiones al final. No lee ni copia credenciales.

## (a) Crear sesión y (b) prompt con imagen

`POST /api/session`:

```json
{
  "agent": "qviendo",
  "model": {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"},
  "title": "qviendo-p0-<marker>-1",
  "location": {"directory": "/home/ldgnu/Proyectos/qviendo"}
}
```

`POST /api/session/{id}/prompt` con imagen sintética:

```json
{
  "text": "... Respondé SOLO JSON del protocolo 1 ...",
  "files": [{
    "uri": "data:image/png;base64,<base64 PNG>",
    "name": "qviendo_p0_synthetic_<marker>.png",
    "description": "frame sintético P0..."
  }]
}
```

Hallazgos de formato:
- El schema OpenAPI usa `PromptInput.FileAttachment`: `uri` es obligatorio. `uri` como data URL (`data:image/png;base64,...`) funciona.
- Un intento previo con `{"data": <base64>, "mime": "image/png", "source": {"type":"inline"}}` devolvió **HTTP 400** (`InvalidRequestError`, `field:"files"`).
- Espera de respuesta: `POST /api/experimental/session/{id}/wait` (bloquea y devuelve 204 al quedar idle) + `GET /api/session/{id}/message?order=asc&limit=50`.
- `GET /api/config` del perfil dedicado: `mcp.servers=[]`, `plugins=[]`, 5 policies deny, 11 permissions deny, `default_agent=qviendo`; `GET /api/agent` incluye `qviendo`; OAuth existente funciona sin key propia.

## (c) Llamadas reales n=10 (imagen + JSON de acción)

| # | latencia (s) | finish | JSON protocolo 1 | ¿vio la imagen? | error |
|---|---|---|---|---|---|
| 1 | 5.224 | stop | no | sí | `actions: []` (falla semántica del contrato) |
| 2 | 4.168 | stop | sí | sí | — |
| 3 | 3.853 | stop | sí | sí | — |
| 4 | 12.016 | stop | sí | sí | — |
| 5 | 10.336 | stop | sí | sí | — |
| 6 | 7.550 | stop | sí | sí | — |
| 7 | 6.618 | stop | sí | sí | — |
| 8 | 9.346 | stop | sí | sí | — |
| 9 | 5.720 | stop | sí | sí | — |
| 10 | 5.338 | stop | sí | sí | — |

- **Latencia (wall, prompt→idle): n=10, p50 = 6.169 s, p95 = 12.016 s** (min 3.853 s, max 12.016 s; p95 nearest-rank `ceil(0.95*n)-1`).
- **El modelo vio la imagen: 10/10** (mencionó círculo rojo, cuadrado/rectángulo azul, botón verde "Continuar" y texto `QVIENDO P0 <marker>`).
- **JSON protocolo 1 válido: 9/10**; la falla fue semántica (`actions: []`), no de visión/parseo.
- Catálogo `/api/model`: 31 modelos de `opencode-go`; primario con `capabilities: {tools: true, input: ["text","image"], output: ["text"]}`, `limit.context=1000000`, `limit.output=384000`.

## (d) Fallback real forzado

Cadena del controlador P0: `deepseek-v4.1-flash` → `muse-ember-1.1-free` → `subq-savant-1.4-free`.

1. **Fallo forzado del primario**: sesión con `opencode-go/modelo-inexistente-p0`; `POST prompt` devolvió HTTP 200 pero la sesión terminó sin texto de asistente (`ok=false`, latencia 0.014 s) → el controlador pasa al siguiente modelo.
2. **`muse-ember-1.1-free` (llamada real)**: respondió `finish=error` en 0.704 s con `provider.invalid-request`:
   `only "auto" is supported for "tool_choice". "none", "required", and named function choices are not currently supported`.
   Es un blocker real del perfil sin tools con ese proveedor/modelo (opencode envía `tool_choice` no-auto al no exponer tools).
3. **`subq-savant-1.4-free` (llamada real)**: **funcionó** en 2.426 s, `finish=stop`, JSON protocolo 1 válido y describió correctamente la imagen sintética (círculo rojo, cuadrado azul, botón "Continuar", texto `QVIENDO P0 <marker>`).

Conclusión: la cadena de fallback se ejercitó realmente y terminó en `subq-savant-1.4-free`; `muse-ember-1.1-free` está presente en `/api/model` pero falla con el perfil tool-less actual (documentado, no oculto). Ambos free figuran en `/api/model`: `muse-ember-1.1-free=true`, `subq-savant-1.4-free=true`.

## (e) Audio nativo (`mimo-v2.6-flash`)

- `/api/model`: `mimo-v2.6-flash` presente, `capabilities.input = ["text","image","audio","video"]`.
- Prueba real: WAV sintético 1.5 s (440 Hz) enviado como
  `files: [{"uri":"data:audio/wav;base64,<...>","name":"...wav"}]`, prompt pidiendo JSON protocolo 1 con `say`/`heard_text`.
- Resultado: HTTP 200, `wait` OK, latencia 7.409 s, JSON protocolo 1 válido, pero el modelo respondió:
  `"say": "No puedo procesar el audio: no hay archivo de audio adjunto accesible en esta sesión, así que no escuché nada.", "heard_text": ""`.
- **Blocker real documentado**: el attachment `data:audio/wav` vía `files[].uri` no llegó al modelo como audio accesible en opencode v2.3.2 (aunque el modelo declara input audio). No se reintentó con otra ruta (fuera de alcance v0); queda pendiente para v2/v3.

## (f) Persistencia y tmpfs (decisión de privacidad)

> **Nota histórica (v1a/v1b)**: las secciones de tmpfs y `--tmpfs` de este
> documento describen el spike P0 y se conservan como evidencia histórica. El
> estado actual de privacidad (data dir privado + import de credenciales +
> cleanup WAL/VACUUM por turno) está en `docs/opencode-privacy.md`.

### Modo default actual (data dir home)

- Con el server dedicado en data dir normal (`~/.local/share/opencode`):
  - Mientras las sesiones existían: `opencode.db` y `opencode.db-wal` contienen marcador/nombre/base64-prefix del frame sintético (`png_b64_prefix` > 0 en DB y WAL; `marker_ascii` 451 en WAL; `filename` 18).
  - Tras `DELETE /api/session/{id}` (14 sesiones borradas, HTTP 204, `GET`→404, 0 fallos): **residual sí** en DB/WAL (`marker_ascii` 466 en WAL, `png_b64_prefix` 42 en WAL; `filename` 12). El borrado lógico no purga WAL/DB.
- Implicación: usar frames reales con la DB normal deja adjuntos/residuales en disco → blocker de privacidad para v1 si no se resuelve.

### Validación de `XDG_DATA_HOME=/dev/shm/qviendo-opencode` (tmpfs)

Probado en server dedicado real con `XDG_DATA_HOME=/dev/shm/qviendo-opencode` y `auth.json` symlinkeado (sin copiar/leer secretos) desde `~/.local/share/opencode/auth.json`:

- **Ubicación: sí funciona** — `opencode debug paths` y el server crearon DB/WAL/SHM en `/dev/shm/qviendo-opencode/opencode/`; el marcador de la sesión de prueba apareció **solo en tmpfs** (`opencode.db-wal` y luego en `opencode.db` tras delete) y **0 hits en `~/.local/share/opencode`**.
- **OAuth: no funciona con DB nueva en tmpfs** — la llamada real al modelo falló en 0.98 s con `provider.auth`: `401 api_key_expired` (`This API key has expired...`) aun con `auth.json` symlinkeado. La credencial refrescada de `opencode-go` que usa el server vive en la DB/estado de `~/.local/share/opencode`, no alcanza con `auth.json` (que además no incluye `opencode-go` en `opencode auth list`). `OPENCODE_DB=/dev/shm/.../opencode.db` con `XDG_DATA_HOME` home produce el mismo 401.
- **Decisión:** NO se deja tmpfs como default del server dedicado porque rompe las llamadas al modelo. Se agregó:
  - `src/qviendo/opencode_server.py`: `prepare_tmpfs_data_dir` / `build_dedicated_env(..., use_tmpfs=False)` (default = data dir home que funciona; `use_tmpfs=True` explícito para probes).
  - `scripts/opencode-dedicated.sh`: arranque dedicado loopback con perfil mínimo; `--tmpfs`/`QVIENDO_OPENCODE_TMPFS` opt-in con warning de que OAuth puede fallar 401.
- **Alternativa propuesta (pendiente decisión humana/upstream):** (1) que opencode soporte credenciales separadas de la DB de sesiones (p. ej. credencial OAuth en `auth.json` refrescada o variable/env file), y así usar `XDG_DATA_HOME` tmpfs sin perder auth; o (2) un export/import de credencial administrado por opencode/el humano hacia la DB tmpfs; o (3) si no, aceptar residual en home DB + purga controlada de sesiones/WAL o usar un proxy directo sin sesiones. El tmpfs de prueba se limpió (`tmpfs_dir_removed: true`).

## (g) Limpieza

- 14 sesiones de prueba eliminadas en la corrida final (`cleanup.failed: {}`), todas `qviendo-p0-<marker>-*` / fallback / audio.
- Sesiones viejas de pruebas previas (`ses_d88ab9132ffeh6tDcIH11YI1o2`, `ses_d88ab90e7ffeU8sXg1jein26GQ`, `ses_d88aa57e2ffeAPgoJOty9ptQgp`) ya habían sido borradas por API en la corrida anterior.
- `/dev/shm/qviendo-opencode` eliminado al terminar el probe.

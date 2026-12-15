# Privacidad del cerebro OpenCode (v1a)

Objetivo: el server dedicado de `qviendo` no debe dejar frames/adjuntos en la
base compartida de OpenCode (`~/.local/share/opencode`), manteniendo el OAuth de
`opencode-go` funcionando. Nada de contenido de credenciales se imprime ni se
loguea.

## Solución real elegida

1. **Data dir propio**: `~/.local/share/qviendo/opencode-data` (modo `0700`)
   expuesto al server dedicado mediante `XDG_DATA_HOME`. Allí viven
   `opencode/opencode.db`, WAL/SHM, logs y sesiones de qviendo.
2. **Credenciales OAuth importadas silenciosamente**:
   - Sólo copiar `auth.json` **no alcanza**: `auth.json` contiene una API key
     `opencode-go` vencida y la llamada real falla con
     `provider.auth: 401 api_key_expired`. La credencial OAuth vigente de
     `opencode` (refresh/access) vive en la tabla `credential` de
     `opencode.db` (integración `opencode`, label `Javier`).
   - Se copia con el mecanismo soportado por OpenCode, sin escribir secretos a
     disco fuera del data dir privado ni imprimirlos:
     ```bash
     # export lee el data dir home; el JSON se filtra en memoria (sólo
     # integrationID opencode / opencode-go) y se pasa por stdin a import.
     XDG_DATA_HOME="$HOME/.local/share/qviendo/opencode-data" \
       opencode auth import --standalone < <(opencode auth export --standalone | ...)
     ```
     En la práctica lo implementa `qviendo.opencode_server.sync_credentials()`
     (subprocess captura stdout en memoria, filtra, nunca lo muestra):
     ```bash
     PYTHONPATH=src python3 -m qviendo.opencode_server --provision
     # forzar re-import: --provision --force
     ```
     El server de `qviendo` refresca esa credencial en su propia DB; no toca la
     DB home.
   - `opencode auth import/export` deben usarse con `--standalone`; si no,
     hablan con el servicio de background y el `XDG_DATA_HOME` se ignora.
3. **Cleanup por turno/sesión**:
   - El brain adapter (`brain/opencode.py`) hace `DELETE /api/session/{id}` al
     terminar cada intento/turno (aunque falle).
   - `opencode_server.cleanup_private_database()` ejecuta, sobre la DB privada:
     backup temporal en tmpfs (`0600`, se borra al terminar) →
     `PRAGMA wal_checkpoint(TRUNCATE)` → `VACUUM` → `PRAGMA wal_checkpoint(TRUNCATE)`.
   - El server dedicado se inicia con `--log-level none` y `cleanup_turn()`
     además limpia logs privados best-effort.
   - `qviendo doctor` reporta `opencode_dedicated` (sólo existencia/modos/booleano
     de credenciales, nunca valores).

### Por qué no se usa tmpfs como default

`XDG_DATA_HOME=/dev/shm/qviendo-opencode` mueve DB/WAL a RAM, pero una DB
nueva sin la credencial importada falla con 401. La credencial importada al
data dir privado en disco (fuera de la DB compartida) resuelve ambos: OAuth OK
y ninguna sesión/frame en la DB home. El modo tmpfs quedó sólo como probe
explícito en `opencode_server.prepare_tmpfs_data_dir()`.

## Evidencia (marcador sintético PNG/PIL, sin capturas reales)

Prueba con imagen PNG 640×360 con texto `qviendo_marker = CLN_<hex>` y payload
base64, sesión real contra `opencode-go/deepseek-v4.1-flash` con el data dir
privado (`XDG_DATA_HOME=~/.local/share/qviendo/opencode-data`):

| Momento | `opencode.db` | `opencode.db-wal` | DB home |
|---|---|---|---|
| Durante la sesión | 0 | `marker_ascii` 18, `png_b64_prefix` 12 | 0 |
| Tras `DELETE /api/session/{id}` | 0 | `marker_ascii` 19, `png_b64_prefix` 13 | 0 |
| Tras `wal_checkpoint(TRUNCATE)` | `marker_ascii` 2, `png_b64_prefix` 2 | 0 | — |
| Tras `VACUUM` + checkpoint | **0** | **0** | **0** |

Conclusión: el borrado lógico por API no purga solo el WAL (residual 19/13);
la combinación checkpoint TRUNCATE + VACUUM elimina el marcador por completo
(0 en DB y WAL), y la DB home nunca ve el frame.

## Comandos útiles

```bash
# Arrancar server dedicado (provisiona credenciales en silencio)
scripts/opencode-dedicated.sh
# Sólo provisionar / limpiar DB privada
scripts/opencode-dedicated.sh --provision
scripts/opencode-dedicated.sh --cleanup
# Equivalente Python
PYTHONPATH=src python3 -m qviendo.opencode_server --provision
PYTHONPATH=src python3 -m qviendo.opencode_server --cleanup
```

El brain adapter usa `DedicatedOpenCodeServer`, que hace provisioning
automáticamente al arrancar y cleanup al cerrar cada `complete()`.

## Nota para v1b

La ruta de cleanup también aplica a sesiones de voz; el `SessionLog` sigue
siendo metadata-only en `$XDG_STATE_HOME/qviendo/sessions.jsonl`. El modal de
confirmación del overlay llamará al mismo hook `confirm_cb` que hoy usa el
control `qviendo confirm approve|deny` (timeout 30 s ⇒ deny).

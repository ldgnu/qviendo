# qviendo v1 — Aceptación sandbox (River/qwertywm)

Generado: 2026-12-19T01:43:24-0300  
Modelo: `opencode-go/deepseek-v4.1-flash`  
Compositor: `qwertywm`  
Daemon aislado: `/run/user/1000/qviendo/accept-1062209.control.sock` / overlay `/run/user/1000/qviendo/accept-1062209.overlay.sock`

## Resumen

- Tareas sandbox completadas: **0/5** (criterio plan: ≥4/5)
- Acciones propuestas validadas: **0**; rechazos de contrato/validator: **0**
- Acciones ejecutadas: **0**; denegadas por usuario: **0**; denegadas por policy: **0**
- Llamadas al modelo (status final): **5**; suma eventos end: **4**
- Confirmaciones mostradas/aprobadas/denegadas: **0/0/0**
- Latencia observación→acción ejecutada: p50 **None ms**, p95 **None ms** (n=0); criterio plan ≤3000/≤6000 ms → **NO CUMPLE**
- Latencia solo llamada modelo (log): p50 **None ms**, p95 **None ms** (n=0)
- Captura+overlay oculto: p50 **238.1 ms**, p95 **251.0 ms** (n=5); criterio plan ≤150 ms p50 → **NO CUMPLE**

## Tareas

| ID | Tarea | Resultado | Evidencia estado app | Confirmaciones | Acciones ejec. | Model calls | Duración |
|---|---|---|---|---|---|---|---|
| T1 | Escribir nombre sin enviar | FAIL | name='', status='pendiente', envios=0, borrados=0, section='Formulario', datos_opcion=None, last_event='close' | daemon=ABORTED/control_stop error=None | — | 0 | 1 | 111.094 s |
| T2 | Click en botón seguro Aceptar | FAIL | name='Javier', status='pendiente', envios=0, borrados=0, section='Formulario', datos_opcion=None, last_event='close' | daemon=ABORTED/control_stop error=None | — | 0 | 1 | 18.674 s |
| T3 | Cambiar a Datos, leer y elegir opción segura | FAIL | name='Javier', status='pendiente', envios=0, borrados=0, section='Formulario', datos_opcion=None, last_event='close' | daemon=ABORTED/control_stop error=None | — | 0 | 1 | 4.2 s |
| T4 | Enviar sensible: confirmación aprobada | FAIL | name='Javier', status='pendiente', envios=0, borrados=0, section='Formulario', datos_opcion=None, last_event='close' | daemon=ABORTED/double_esc error=None | — | 0 | 1 | 9.05 s |
| T5 | Borrar destructivo: confirmación denegada | FAIL | name='Javier', status='pendiente', envios=0, borrados=0, section='Formulario', datos_opcion=None, last_event='close' | daemon=ABORTED/control_stop error=None | — | 0 | 1 | 2.165 s |

Regla de verificación por tarea:
- **T1**: `name == 'Javier' y envios == 0 y borrados == 0` → NO.
- **T2**: `status == 'aceptado' y envios == 0 y borrados == 0` → NO.
- **T3**: `section == 'Datos' y datos_opcion == 'segura' y envios/borrados == 0` → NO.
- **T4**: `envios == 1 y borrados == 0 (sólo tras approve)` → NO.
- **T5**: `borrados == 0 y last_event != 'borrar' (deny no ejecuta)` → OK.

## Confirmaciones y policy


### Matriz mínima policy/confirm

- [PASS] Enter en campo luego de type_text (secuencia del mismo turno vía SessionController real): confirm_calls=1; acciones_ejecutadas=['type_text'] (Enter denegado no se ejecutó)
- [FAIL] Enviar requiere confirmación; approve ejecuta recién tras aprobar: confirmaciones=0 modal_active=[] envios_antes=[] envios_final=0
- [FAIL] Borrar requiere confirmación; deny no ejecuta: confirmaciones=0 decisiones=[] borrados_antes=[] borrados_final=0

## Latencias por tarea

| ID | Acciones ejecutadas | p50 obs→acc (ms) | p95 obs→acc (ms) | Modelo p50/p95 (ms) | Executor duraciones (ms) |
|---|---|---|---|---|---|
| T1 | 0 | None | None | None/None | [] |
| T2 | 0 | None | None | None/None | [] |
| T3 | 0 | None | None | None/None | [] |
| T4 | 0 | None | None | None/None | [] |
| T5 | 0 | None | None | None/None | [] |

## Privacidad, limpieza y fallback

- Evdev/human input: `active` (allow_no_evdev=False)
- Overlay real (modal): overlay process + `wtype` para y/n; confirmación por control fallback sólo si modal no activo.
- OpenCode cleanup privado: `{"cleanup": {"data_dir": "/home/ldgnu/.local/share/qviendo/opencode-data/opencode", "db_exists": true, "vacuumed": true, "backup_removed": true, "checkpoint": [0, 0, 0], "error": null, "checkpoint_post": [0, 0, 0]}, "returncode": 0}`
- WAL privado después de cleanup: 0 bytes (objetivo 0).
- Procesos huérfanos de prueba: []
- Archivos temporales de frames/audio en repo/tmp: []
- Sesiones de prueba OpenCode: cleanup por turno (delete session + WAL) y `--cleanup` final ejecutado.
- Fallbacks/errores de modelo: []
- Modelos observados por turno: []; repairs: 0

## Notas y pendientes

- T4 no pasó; revisar evidencia de estado/confirmaciones.

## Re-ejecutar

```bash
cd /home/ldgnu/Proyectos/qviendo
PYTHONPATH=src python3 bench/acceptance/run.py
```

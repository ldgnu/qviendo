# qviendo v1 — Aceptación sandbox (River/qwertywm)

Generado: 2026-12-18T22:36:37-0300  
Modelo: `opencode-go/deepseek-v4.1-flash`  
Compositor: `qwertywm`  
Daemon aislado: `/run/user/1000/qviendo/accept-321845.control.sock` / overlay `/run/user/1000/qviendo/accept-321845.overlay.sock`

## Resumen

- Tareas sandbox completadas: **0/1** (criterio plan: ≥4/5)
- Acciones propuestas validadas: **0**; rechazos de contrato/validator: **0**
- Acciones ejecutadas: **0**; denegadas por usuario: **0**; denegadas por policy: **0**
- Llamadas al modelo (status final): **3**; suma eventos end: **3**
- Confirmaciones mostradas/aprobadas/denegadas: **0/0/0**
- Latencia observación→acción ejecutada: p50 **None ms**, p95 **None ms** (n=0); criterio plan ≤3000/≤6000 ms → **NO CUMPLE**
- Latencia solo llamada modelo (log): p50 **None ms**, p95 **None ms** (n=0)
- Captura+overlay oculto: p50 **531.7 ms**, p95 **555.8 ms** (n=5); criterio plan ≤150 ms p50 → **NO CUMPLE**

## Tareas

| ID | Tarea | Resultado | Evidencia estado app | Confirmaciones | Acciones ejec. | Model calls | Duración |
|---|---|---|---|---|---|---|---|
| T1 | Escribir nombre sin enviar | FAIL | name='', status='pendiente', envios=0, borrados=0, section='Formulario', datos_opcion=None, last_event='close' | daemon=ABORTED/control_stop error=None | — | 0 | 3 | 19.311 s |

Regla de verificación por tarea:
- **T1**: `name == 'Javier' y envios == 0 y borrados == 0` → NO.

## Confirmaciones y policy


### Matriz mínima policy/confirm

- [PASS] Enter en campo luego de type_text (secuencia del mismo turno vía SessionController real): confirm_calls=1; acciones_ejecutadas=['type_text'] (Enter denegado no se ejecutó)

## Latencias por tarea

| ID | Acciones ejecutadas | p50 obs→acc (ms) | p95 obs→acc (ms) | Modelo p50/p95 (ms) | Executor duraciones (ms) |
|---|---|---|---|---|---|
| T1 | 0 | None | None | None/None | [] |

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

## Re-ejecutar

```bash
cd /home/ldgnu/Proyectos/qviendo
PYTHONPATH=src python3 bench/acceptance/run.py
```

# STT benchmark — qviendo

Metodología y estado del benchmark head-to-head de STT (plan §11.1). El ganador
por métrica es el default de `qviendo` (`qviendo.stt.DEFAULT_ENGINE`, hoy `groq`
/ `whisper-large-v3`).

## Piezas

| Archivo | Rol |
|---|---|
| `bench/stt/corpus/manifest.tsv` | 44 frases de referencia (español rioplatense + jerga técnica): `id`, `archivo`, `texto_ref`, `condiciones`, `tags` (las entidades esperadas van como `ent:a|b`). |
| `bench/stt/corpus/audio/` | WAV 16 kHz mono de cada frase. **No se commitea** (`.gitignore`: voces locales). |
| `bench/stt/run.py` | Corre un motor sobre el corpus y agrega un JSON por toma a `bench/stt/results/<motor>.jsonl`. |
| `bench/stt/evaluate.py` | WER (con y sin acentos), CER, entidades técnicas, p50/p95 y ranking → `report.md`. |
| `bench/stt/results/` | JSONL + `report.md` locales (gitignored). |

## Grabar el corpus (una vez, en la máquina con micrófono)

En Endymion (mic JBL TOUR ONE M2 o headset Redragon), con `pw-record`:

```bash
cd ~/Proyectos/qviendo   # o el clone donde esté el repo
mkdir -p bench/stt/corpus/audio
while IFS=$'\t' read -r id archivo texto condiciones tags; do
  [ "$id" = "id" ] && continue
  echo "Grabá y leé: $texto"
  pw-record --rate 16000 --channels 1 --format s16 "bench/stt/corpus/$archivo"
done < bench/stt/corpus/manifest.tsv
```

Reglas: un WAV por fila, 16 kHz mono s16, sin recortar el silencio inicial; no
persistir audio de sesiones reales de qviendo (el corpus de benchmark es
explícito y versionado sin los WAV). Repetir la sesión de grabación completa si
cambia el micrófono/condiciones y anotarlo en `condiciones`.

## Correr el benchmark

```bash
cd ~/Proyectos/qviendo
mkdir -p bench/stt/results

# Groq (disponible hoy; key en GROQ_API_KEY o ~/.config/groq/api_key)
PYTHONPATH=src python3 bench/stt/run.py --engine groq \
  --corpus bench/stt/corpus --out bench/stt/results/groq.jsonl --runs 3

# Qwen3-ASR-1.7B local (venv con qwen-asr; GPU ROCm o CPU)
PYTHONPATH=src ~/.local/share/qviendo/venv/bin/python bench/stt/run.py \
  --engine qwen --model Qwen/Qwen3-ASR-1.7B \
  --corpus bench/stt/corpus --out bench/stt/results/qwen.jsonl --runs 3

# Otros batch (cuando el adapter deje de estar dormido)
PYTHONPATH=src python3 bench/stt/run.py --engine opencode-audio \
  --model mimo-v2.6-flash --corpus bench/stt/corpus \
  --out bench/stt/results/opencode-mimo.jsonl --runs 3

# Reporte agregado
python3 bench/stt/evaluate.py bench/stt/results/*.jsonl \
  --out bench/stt/results/report.md
```

`--runs 3` repite el corpus tres veces (una línea JSON por toma, con `run`).
Si faltan WAV el registro queda `missing_audio` y `run.py` sale con código 3;
un motor dormido (`qwen`, `freellmapi`, `opencode-audio`) registra
`not_configured` sin abortar el resto.

## Métricas y criterio

- **WER**: normalizado (minúsculas, sin puntuación, espacios colapsados),
  micro-promedio sobre tomas `status=ok`; variante sin acentos en paralelo.
- **CER**: distancia de caracteres sobre el texto normalizado.
- **Entidades**: proporción de tokens `ent:` presentes en la hipótesis
  (normalizado sin acentos); mide nombres técnicos (qwerty, Heroic, Groq,
  Control+space, SKUA…).
- **Latencia**: p50/p95 por transcripción de un WAV completo; se mide también
  `fin de voz → texto` en el flujo real (`listen`/hotkey).
- **Ranking** (`evaluate.py`): primero entidades correctas ↓, después WER ↑,
  después p50 ↑. El ganador se configura en `src/qviendo/stt/__init__.py`
  (`DEFAULT_ENGINE`) y se justifica acá.

## Estado de motores (19/12/2026)

| Motor | Estado | Nota |
|---|---|---|
| `groq` (`whisper-large-v3`) | **disponible / default** | Validado con mic JBL; ~10 s por audio de 20 s. `turbo` dio peor texto. |
| `qwen` (`Qwen3-ASR-1.7B`) | dormido (`not_configured`) | Falta instalar `qwen-asr` en el venv de Endymion; ROCm gfx1032 o CPU. |
| `freellmapi` (Gemini audio) | dormido (`disabled`) | Dio HTTP 502 (Cloudflare); sólo si se habilita `FREELLMAPI_API_KEY`. |
| `opencode-audio` (`mimo-v2.6-flash` / `gemini-4-argon`) | dormido (`not_configured`) | Audio nativo no llega al modelo por `files[].uri` (blocker documentado). |
| `opencode-voice` (`gpt-live-1`) | en vivo (WebRTC) | No usa `run.py` batch: evaluar con lista manual de 10–15 frases midiendo latencia de turno/calidad percibida. |

## Validación del harness (smoke sintético, 19/12/2026)

El harness se corrió de punta a punta con 3 frases de `manifest.tsv` sintetizadas
con TTS (edge) → WAV 16 kHz mono (`ffmpeg`) → `run.py --engine groq` → `evaluate.py`:
3/3 tomas `ok`, WER 0.333, CER 0.129, entidades 1/4, latencia p50 290 ms / p95 606 ms.
Sirve para probar el pipeline y la ruta real de Groq, **no** es el benchmark: la voz
TTS no representa micrófono real y las entidades técnicas (`Qwen3-ASR`, `git status`)
se degradan con voz sintética. El corpus real de 44 WAV se graba en Endymion.

## Pendiente para cerrar issue #2

1. Grabar los 44 WAV en Endymion (manifest ya listo) y correr `groq` con `--runs 3`.
2. Desbloquear/instalar al menos `qwen` local (o documentar el descarte con el
   intento real) y correrlo sobre el mismo corpus.
3. Evaluación en vivo de `opencode-voice` con la lista manual (10–15 frases).
4. Reporte final en `bench/stt/results/report.md` + elección de ganador
   configurada (`DEFAULT_ENGINE`) y prueba hablada completa (`listen`/hotkey).

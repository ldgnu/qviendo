#!/usr/bin/env python3
"""Harness de benchmark STT de qviendo (una pasada por motor sobre el corpus).

Lee ``bench/stt/corpus/manifest.tsv`` (id, archivo, texto_ref, condiciones, tags),
transcribe cada WAV con el adapter STT pedido y agrega una línea JSON por toma al
JSONL de salida (``--out``). Nunca imprime ni persiste audio, keys ni tokens:
el ``error`` de cada registro es un mensaje corto y saneado por el adapter.

Uso:
  PYTHONPATH=src python3 bench/stt/run.py --engine groq \
      --corpus bench/stt/corpus --out bench/stt/results/groq.jsonl --runs 3

Notas:
- ``--runs N`` repite el corpus N veces (el plan pide 3 corridas por motor).
- Si un audio falta, el registro queda ``status="missing_audio"`` y no se llama
  al motor (así se puede versionar el manifest sin commitear voces).
- Motores dormidos (qwen, freellmapi, opencode-audio) registran
  ``status="not_configured"`` sin abortar; ``opencode-voice`` es en vivo
  (WebRTC), no batch: se rechaza acá y se evalúa aparte (docs/stt-bench.md).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

MANIFEST_COLUMNS = ["id", "archivo", "texto_ref", "condiciones", "tags"]
BATCH_ENGINES = ["groq", "qwen", "opencode-audio", "freellmapi"]
LIVE_ONLY_ENGINES = ["opencode-voice"]


def load_manifest(corpus_dir: Path) -> list[dict]:
    """Carga y valida el manifest TSV del corpus (lanza ValueError si está mal)."""
    path = Path(corpus_dir) / "manifest.tsv"
    if not path.is_file():
        raise ValueError(f"manifest inexistente: {path}")
    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        if reader.fieldnames != MANIFEST_COLUMNS:
            raise ValueError(
                f"columnas del manifest inválidas: {reader.fieldnames!r} != {MANIFEST_COLUMNS!r}"
            )
        rows = []
        seen: set[str] = set()
        for line_no, row in enumerate(reader, start=2):
            if None in row or any(v is None for v in row.values()):
                raise ValueError(f"manifest línea {line_no}: columnas incompletas")
            rid = row["id"].strip()
            if not rid or rid in seen:
                raise ValueError(f"manifest línea {line_no}: id vacío o repetido ({rid!r})")
            seen.add(rid)
            if not row["texto_ref"].strip():
                raise ValueError(f"manifest línea {line_no}: texto_ref vacío")
            rows.append({k: (v or "").strip() for k, v in row.items()})
    return rows


def parse_entities(tags: str) -> list[str]:
    """Extrae las entidades de espera de la columna ``tags`` (tokens ``ent:a|b``)."""
    out: list[str] = []
    for token in tags.split(","):
        token = token.strip()
        if token.startswith("ent:"):
            for ent in token[4:].split("|"):
                ent = ent.strip()
                if ent and ent not in out:
                    out.append(ent)
    return out


def _resolve_audio(corpus_dir: Path, archivo: str) -> Path:
    p = Path(archivo)
    return p if p.is_absolute() else Path(corpus_dir) / p


def _sanitize_error(exc: BaseException) -> str:
    msg = str(exc).replace("\n", " ").strip()
    return f"{type(exc).__name__}: {msg[:200]}" if msg else type(exc).__name__


def run_engine(engine: str, corpus_dir: Path, out_path: Path, model: str | None = None,
               runs: int = 1, language: str = "es", limit: int | None = None) -> dict:
    """Corre ``runs`` pasadas del corpus con ``engine`` y escribe el JSONL."""
    from qviendo.stt import STTCancelled, STTError, STTNotConfigured, get_stt

    rows = load_manifest(corpus_dir)
    if limit is not None:
        rows = rows[:limit]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs = {"model": model} if model else {}

    counts: dict[str, int] = {}
    with out_path.open("a", encoding="utf-8") as out:
        for run_no in range(1, runs + 1):
            adapter = None
            init_error: str | None = None
            try:
                adapter = get_stt(engine, **kwargs)
            except Exception as exc:  # STTNotConfigured y otros de config
                init_error = _sanitize_error(exc)
            for row in rows:
                wav_path = _resolve_audio(corpus_dir, row["archivo"])
                rec = {
                    "id": row["id"],
                    "engine": engine,
                    "model": model or (getattr(adapter, "model", None) if adapter else None),
                    "run": run_no,
                    "ref": row["texto_ref"],
                    "condiciones": row["condiciones"],
                    "entities": parse_entities(row["tags"]),
                    "hyp": "",
                    "latency_ms": None,
                    "status": "ok",
                    "error": None,
                }
                if init_error is not None:
                    rec["status"] = "not_configured"
                    rec["error"] = init_error
                elif not wav_path.is_file():
                    rec["status"] = "missing_audio"
                else:
                    assert adapter is not None
                    try:
                        wav_bytes = wav_path.read_bytes()
                        t0 = time.perf_counter()
                        text = adapter.transcribe(wav_bytes, language=language)
                        rec["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
                        rec["hyp"] = (text or "").strip()
                    except STTNotConfigured as exc:
                        rec["status"] = "not_configured"
                        rec["error"] = _sanitize_error(exc)
                        adapter = None  # no insistir motor dormido
                    except STTCancelled as exc:
                        rec["status"] = "cancelled"
                        rec["error"] = _sanitize_error(exc)
                    except STTError as exc:
                        rec["status"] = "error"
                        rec["error"] = _sanitize_error(exc)
                    except Exception as exc:
                        rec["status"] = "error"
                        rec["error"] = _sanitize_error(exc)
                counts[rec["status"]] = counts.get(rec["status"], 0) + 1
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
    return counts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Benchmark STT qviendo (por motor)")
    ap.add_argument("--engine", required=True,
                    choices=BATCH_ENGINES + LIVE_ONLY_ENGINES)
    ap.add_argument("--corpus", default=str(Path(__file__).resolve().parent / "corpus"))
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default=None)
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--language", default="es")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args(argv)

    if args.engine in LIVE_ONLY_ENGINES:
        print("opencode-voice (gpt-live-1) es en vivo por WebRTC: no usa el harness batch; "
              "evaluarlo con la lista manual de docs/stt-bench.md", file=sys.stderr)
        return 2
    if args.runs < 1:
        print("--runs debe ser >= 1", file=sys.stderr)
        return 2
    try:
        counts = run_engine(args.engine, Path(args.corpus), Path(args.out),
                            model=args.model, runs=args.runs, language=args.language,
                            limit=args.limit)
    except ValueError as exc:
        print(f"corpus inválido: {exc}", file=sys.stderr)
        return 2
    print(f"{args.engine} → {args.out}: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    if counts and set(counts) == {"missing_audio"}:
        print("no hay audio en el corpus (grabar WAV 16 kHz mono en bench/stt/corpus/audio/)",
              file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())

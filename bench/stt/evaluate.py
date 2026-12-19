#!/usr/bin/env python3
"""Evaluador del benchmark STT de qviendo.

Toma uno o más JSONL generados por ``bench/stt/run.py`` y produce un reporte
markdown con: tomas OK/total, WER (con acentos y sin acentos), CER, exactitud
de entidades técnicas y latencia p50/p95 por motor+modelo. El ranking usa el
criterio del plan: primero entidades correctas, después WER y después p50.

Uso:
  python3 bench/stt/evaluate.py bench/stt/results/*.jsonl --out bench/stt/results/report.md
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
from pathlib import Path

_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WS_RE = re.compile(r"\s+")


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def normalize(text: str, *_args, strip: bool = False, **_kwargs) -> str:
    """Minúsculas, sin puntuación, espacios colapsados; opcionalmente sin acentos."""
    text = (text or "").lower()
    if strip:
        text = strip_accents(text)
    text = _PUNCT_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def levenshtein(seq_a, seq_b) -> int:
    """Distancia de edición (inserción/borrado/sustitución) entre dos secuencias."""
    if len(seq_a) < len(seq_b):
        seq_a, seq_b = seq_b, seq_a
    previous = list(range(len(seq_b) + 1))
    for i, a in enumerate(seq_a, start=1):
        current = [i]
        for j, b in enumerate(seq_b, start=1):
            cost = 0 if a == b else 1
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost))
        previous = current
    return previous[-1]


def word_edits(ref: str, hyp: str) -> tuple[int, int]:
    ref_tokens = normalize(ref).split()
    hyp_tokens = normalize(hyp).split()
    return levenshtein(ref_tokens, hyp_tokens), len(ref_tokens)


def wer(ref: str, hyp: str) -> float:
    edits, n = word_edits(ref, hyp)
    if n == 0:
        return 0.0 if not normalize(hyp) else 1.0
    return edits / n


def cer(ref: str, hyp: str) -> float:
    r = normalize(ref)
    h = normalize(hyp)
    if not r:
        return 0.0 if not h else 1.0
    return levenshtein(r, h) / len(r)


def entity_hits(entities: list[str], hyp: str) -> tuple[int, int]:
    """Cuenta entidades esperadas presentes en la hipótesis (sin acentos ni mayúsculas)."""
    norm_hyp = normalize(hyp, strip=True)
    hits = 0
    for ent in entities or []:
        needle = normalize(ent, strip=True)
        if needle and needle in norm_hyp:
            hits += 1
    return hits, len(entities or [])


def percentile(values: list[float], pct: float) -> float | None:
    """Percentil nearest-rank sobre valores ya medidos (0..100)."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = max(1, math.ceil((pct / 100.0) * len(ordered)))
    return float(ordered[min(rank, len(ordered)) - 1])


def load_records(paths: list[str | Path]) -> list[dict]:
    records: list[dict] = []
    for path in paths:
        for line_no, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: JSON inválido: {exc}") from None
    return records


def summarize(records: list[dict]) -> list[dict]:
    """Agrupa por (engine, model) y calcula las métricas del benchmark."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for rec in records:
        key = (str(rec.get("engine") or "?"), str(rec.get("model") or "-"))
        groups.setdefault(key, []).append(rec)
    out = []
    for (engine, model), recs in sorted(groups.items()):
        ok = [r for r in recs if r.get("status") == "ok"]
        edits = 0
        words = 0
        edits_plain = 0
        words_plain = 0
        cer_sum = 0.0
        ent_hits = 0
        ent_total = 0
        latencies = []
        for r in ok:
            ref = r.get("ref") or ""
            hyp = r.get("hyp") or ""
            e, n = word_edits(ref, hyp)
            edits += e
            words += n
            # WER sin acentos por documento (normalizando tokens sin acentos)
            ep, np_ = _word_edits_plain(ref, hyp)
            edits_plain += ep
            words_plain += np_
            cer_sum += cer(ref, hyp)
            h, t = entity_hits(r.get("entities") or [], hyp)
            ent_hits += h
            ent_total += t
            if isinstance(r.get("latency_ms"), (int, float)):
                latencies.append(float(r["latency_ms"]))
        n_ok = len(ok)
        statuses: dict[str, int] = {}
        for r in recs:
            st = str(r.get("status") or "?")
            statuses[st] = statuses.get(st, 0) + 1
        out.append({
            "engine": engine,
            "model": model,
            "n_total": len(recs),
            "n_ok": n_ok,
            "statuses": statuses,
            "wer": (edits / words) if words else None,
            "wer_plain": (edits_plain / words_plain) if words_plain else None,
            "cer": (cer_sum / n_ok) if n_ok else None,
            "entities_hits": ent_hits,
            "entities_total": ent_total,
            "entities": (ent_hits / ent_total) if ent_total else None,
            "p50_ms": percentile(latencies, 50),
            "p95_ms": percentile(latencies, 95),
        })
    return out


def _word_edits_plain(ref: str, hyp: str) -> tuple[int, int]:
    ref_tokens = normalize(ref, strip=True).split()
    hyp_tokens = normalize(hyp, strip=True).split()
    return levenshtein(ref_tokens, hyp_tokens), len(ref_tokens)


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


def _ms(v: float | None) -> str:
    return "—" if v is None else f"{v:.0f} ms"


def _fmt(v: float | None) -> str:
    return "—" if v is None else f"{v:.3f}"


def rank(groups: list[dict]) -> list[dict]:
    """Ordena por: entidades correctas ↓, WER ↑, p50 ↑ (sólo grupos con tomas OK)."""

    def key(g: dict):
        ent = g["entities"] if g["entities"] is not None else -1.0
        w = g["wer"] if g["wer"] is not None else 2.0
        p = g["p50_ms"] if g["p50_ms"] is not None else float("inf")
        return (-ent, w, p)

    return sorted([g for g in groups if g["n_ok"] > 0], key=key)


def render_report(groups: list[dict], sources: list[str] | None = None) -> str:
    lines = ["# STT benchmark — qviendo", ""]
    if sources:
        lines.append("Fuentes: " + ", ".join(f"`{Path(s).name}`" for s in sources))
        lines.append("")
    lines += [
        "Criterio de selección (plan §11.1): primero **entidades técnicas correctas**, "
        "después **WER** y por último **p50** (latencia). WER/CER son micro-promedio sobre "
        "las tomas `status=ok`; la latencia es por transcripción de un WAV completo.",
        "",
        "| # | Motor | Modelo | OK/Total | WER | WER sin acentos | CER | Entidades | p50 | p95 |",
        "|---|-------|--------|----------|-----|-----------------|-----|-----------|-----|-----|",
    ]
    ranked = rank(groups)
    for i, g in enumerate(ranked, start=1):
        ent = "—" if g["entities"] is None else f"{g['entities_hits']}/{g['entities_total']} ({_pct(g['entities'])})"
        lines.append(
            f"| {i} | {g['engine']} | {g['model']} | {g['n_ok']}/{g['n_total']} | {_fmt(g['wer'])} | "
            f"{_fmt(g['wer_plain'])} | {_fmt(g['cer'])} | {ent} | {_ms(g['p50_ms'])} | {_ms(g['p95_ms'])} |"
        )
    if not ranked:
        lines.append("| — | — | — | 0/0 | — | — | — | — | — | — |")
    lines.append("")
    if ranked:
        w = ranked[0]
        lines += [
            f"**Ganador por métrica:** `{w['engine']}` / `{w['model']}` "
            f"(entidades {_pct(w['entities'])}, WER {_fmt(w['wer'])}, p50 {_ms(w['p50_ms'])}).",
            "",
        ]
    no_ok = [g for g in groups if g["n_ok"] == 0]
    if no_ok:
        lines.append("## Motores sin tomas OK")
        lines.append("")
        for g in no_ok:
            st = ", ".join(f"{k}={v}" for k, v in sorted(g["statuses"].items()))
            lines.append(f"- `{g['engine']}` / `{g['model']}`: {st}")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evalúa JSONL del benchmark STT de qviendo")
    ap.add_argument("files", nargs="+", help="JSONL de bench/stt/run.py")
    ap.add_argument("--out", default=None, help="reporte markdown de salida")
    args = ap.parse_args(argv)
    try:
        records = load_records(args.files)
    except (OSError, ValueError) as exc:
        print(f"error leyendo resultados: {exc}", file=sys.stderr)
        return 2
    if not records:
        print("sin registros para evaluar", file=sys.stderr)
        return 2
    report = render_report(summarize(records), args.files)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(report, encoding="utf-8")
        print(f"reporte → {args.out}")
    else:
        print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())

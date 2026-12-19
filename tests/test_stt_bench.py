import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
BENCH_DIR = REPO / "bench" / "stt"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


stt_run = _load("qviendo_bench_stt_run", BENCH_DIR / "run.py")
stt_eval = _load("qviendo_bench_stt_evaluate", BENCH_DIR / "evaluate.py")


class TestManifest(unittest.TestCase):
    def test_manifest_valido_y_completo(self):
        rows = stt_run.load_manifest(BENCH_DIR / "corpus")
        self.assertGreaterEqual(len(rows), 40)
        ids = [r["id"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        archivos = [r["archivo"] for r in rows]
        self.assertEqual(len(archivos), len(set(archivos)))
        self.assertTrue(all(a.startswith("audio/") and a.endswith(".wav") for a in archivos))
        self.assertTrue(all(r["condiciones"] for r in rows))
        con_entidades = [r for r in rows if stt_run.parse_entities(r["tags"])]
        self.assertGreaterEqual(len(con_entidades), 30)

    def test_manifest_columnas_invalidas(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "manifest.tsv").write_text("id\tarchivo\n1\ta.wav\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                stt_run.load_manifest(Path(td))

    def test_parse_entities(self):
        self.assertEqual(stt_run.parse_entities("tecnica,normal,ent:Groq|qwen,ent:Groq"), ["Groq", "qwen"])
        self.assertEqual(stt_run.parse_entities("normal"), [])


class TestMetrics(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(stt_eval.normalize("  ¡Hola,   MUNDO! "), "hola mundo")
        self.assertEqual(stt_eval.normalize("Córdoba"), "córdoba")
        self.assertEqual(stt_eval.normalize("Córdoba", strip=True), "cordoba")

    def test_wer_and_cer(self):
        self.assertEqual(stt_eval.wer("hola mundo", "hola mundo"), 0.0)
        self.assertEqual(stt_eval.wer("hola mundo", "hola"), 0.5)
        self.assertEqual(stt_eval.wer("hola mundo", "chau mundo mundo"), 1.0)
        self.assertEqual(stt_eval.wer("hola", "hola", ), 0.0)
        self.assertEqual(stt_eval.cer("hola", "hola"), 0.0)
        self.assertAlmostEqual(stt_eval.cer("hola", "hola!"), 0.0)
        self.assertAlmostEqual(stt_eval.cer("hola", "cola"), 0.25)

    def test_accent_insensitive_wer(self):
        ref, hyp = "Córdoba y Qwen3-ASR", "cordoba y qwen3 asr"
        # El WER primario conserva acentos (1 palabra distinta de 4); la variante
        # sin acentos normaliza ambos lados.
        self.assertAlmostEqual(stt_eval.wer(ref, hyp), 0.25)
        self.assertEqual(stt_eval._word_edits_plain(ref, hyp)[0], 0)

    def test_entities(self):
        hits, total = stt_eval.entity_hits(["Groq", "Control+space", "SKUA"], "probá groq con control space")
        self.assertEqual((hits, total), (2, 3))
        self.assertEqual(stt_eval.entity_hits([], "lo que sea"), (0, 0))

    def test_percentile(self):
        vals = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
        self.assertEqual(stt_eval.percentile(vals, 50), 50.0)
        self.assertEqual(stt_eval.percentile(vals, 95), 100.0)
        self.assertEqual(stt_eval.percentile([7], 50), 7.0)
        self.assertIsNone(stt_eval.percentile([], 50))


class TestSummarizeReport(unittest.TestCase):
    def _rec(self, engine, model, ref, hyp, status="ok", lat=100.0, entities=None, run=1):
        return {
            "id": "0001", "engine": engine, "model": model, "run": run, "ref": ref,
            "entities": entities or [], "hyp": hyp, "latency_ms": lat, "status": status,
            "error": None if status == "ok" else "algo",
        }

    def test_ranking_y_reporte(self):
        recs = [
            self._rec("groq", "whisper-large-v3", "abrí Heroic", "abrí Heroic", lat=120.0,
                      entities=["Heroic"]),
            self._rec("groq", "whisper-large-v3", "abrí Heroic", "abrí heroic", lat=180.0,
                      entities=["Heroic"]),
            self._rec("qwen", "Qwen3-ASR-1.7B", "abrí Heroic", "abrí", lat=500.0,
                      entities=["Heroic"]),
            self._rec("qwen", "Qwen3-ASR-1.7B", "abrí Heroic", "", lat=None,
                      status="error", entities=["Heroic"]),
            self._rec("freellmapi", "gemini", "abrí Heroic", "", lat=None,
                      status="not_configured", entities=["Heroic"]),
        ]
        groups = {g["engine"]: g for g in stt_eval.summarize(recs)}
        self.assertEqual(groups["groq"]["n_ok"], 2)
        self.assertEqual(groups["groq"]["n_total"], 2)
        self.assertEqual(groups["groq"]["wer"], 0.0)
        self.assertEqual(groups["groq"]["entities"], 1.0)
        self.assertEqual(groups["groq"]["p50_ms"], 120.0)
        self.assertEqual(groups["qwen"]["n_ok"], 1)
        self.assertEqual(groups["qwen"]["wer"], 0.5)
        self.assertEqual(groups["freellmapi"]["n_ok"], 0)

        report = stt_eval.render_report(list(groups.values()), ["a.jsonl"])
        self.assertIn("| 1 | groq | whisper-large-v3 | 2/2 |", report)
        self.assertIn("**Ganador por métrica:** `groq`", report)
        self.assertIn("Motores sin tomas OK", report)
        self.assertIn("`freellmapi` / `gemini`: not_configured=1", report)

    def test_sin_tomas_ok(self):
        groups = stt_eval.summarize([self._rec("qwen", "Qwen3", "a", "", status="not_configured")])
        report = stt_eval.render_report(groups)
        self.assertNotIn("Ganador", report)
        self.assertIn("no_ok", report.replace("sin tomas OK", "no_ok"))

    def test_main_escribe_reporte(self):
        with tempfile.TemporaryDirectory() as td:
            jl = Path(td, "r.jsonl")
            jl.write_text(json.dumps(self._rec("groq", "m", "hola", "hola")), encoding="utf-8")
            out = Path(td, "report.md")
            self.assertEqual(stt_eval.main([str(jl), "--out", str(out)]), 0)
            self.assertIn("STT benchmark", out.read_text(encoding="utf-8"))


class FakeAdapter:
    def __init__(self, text="hola mundo", model="fake-model"):
        self.model = model
        self._text = text
        self.calls = 0

    def transcribe(self, wav_bytes, language="es", cancel_event=None):
        self.calls += 1
        assert wav_bytes
        return self._text


class TestRunEngine(unittest.TestCase):
    def _corpus(self, td: Path, wavs: bool = True, n: int = 2):
        lines = ["id\tarchivo\ttexto_ref\tcondiciones\ttags"]
        for i in range(1, n + 1):
            lines.append(f"000{i}\taudio/000{i}.wav\thola mundo\tmic=fake\ttecnica,ent:hola")
            if wavs:
                Path(td, "audio").mkdir(exist_ok=True)
                Path(td, "audio", f"000{i}.wav").write_bytes(b"RIFFFAKE")
        Path(td, "manifest.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_corre_con_fake_y_acumula_runs(self):
        with tempfile.TemporaryDirectory() as td:
            self._corpus(Path(td))
            out = Path(td, "out.jsonl")
            fake = FakeAdapter()
            with mock.patch("qviendo.stt.get_stt", return_value=fake):
                counts = stt_run.run_engine("groq", Path(td), out, model=None, runs=2)
            self.assertEqual(counts, {"ok": 4})
            recs = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(recs), 4)
            self.assertEqual({r["run"] for r in recs}, {1, 2})
            self.assertEqual({r["hyp"] for r in recs}, {"hola mundo"})
            self.assertEqual({r["model"] for r in recs}, {"fake-model"})
            self.assertTrue(all(r["latency_ms"] >= 0 for r in recs))
            self.assertEqual(recs[0]["entities"], ["hola"])
            self.assertEqual(fake.calls, 4)

    def test_missing_audio_no_llama_al_motor(self):
        with tempfile.TemporaryDirectory() as td:
            self._corpus(Path(td), wavs=False)
            out = Path(td, "out.jsonl")
            fake = FakeAdapter()
            with mock.patch("qviendo.stt.get_stt", return_value=fake):
                counts = stt_run.run_engine("groq", Path(td), out, runs=1)
            self.assertEqual(counts, {"missing_audio": 2})
            self.assertEqual(fake.calls, 0)
            self.assertEqual(stt_run.main(["--engine", "groq", "--corpus", td, "--out", str(out)]), 3)

    def test_not_configured_se_registra_sin_abortar(self):
        from qviendo.stt import STTNotConfigured

        with tempfile.TemporaryDirectory() as td:
            self._corpus(Path(td))
            out = Path(td, "out.jsonl")
            with mock.patch("qviendo.stt.get_stt", side_effect=STTNotConfigured("motor dormido")):
                counts = stt_run.run_engine("qwen", Path(td), out, runs=1)
            self.assertEqual(counts, {"not_configured": 2})
            rec = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(rec["status"], "not_configured")
            self.assertIn("motor dormido", rec["error"])

    def test_error_del_motor_se_registra(self):
        from qviendo.stt import STTError

        class Boom(FakeAdapter):
            def transcribe(self, *a, **kw):
                raise STTError("HTTP 500")

        with tempfile.TemporaryDirectory() as td:
            self._corpus(Path(td), n=1)
            out = Path(td, "out.jsonl")
            with mock.patch("qviendo.stt.get_stt", return_value=Boom()):
                counts = stt_run.run_engine("groq", Path(td), out, runs=1)
            self.assertEqual(counts, {"error": 1})
            rec = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(rec["status"], "error")
            self.assertIn("STTError: HTTP 500", rec["error"])

    def test_opencode_voice_en_vivo_no_es_batch(self):
        self.assertEqual(stt_run.main(["--engine", "opencode-voice", "--out", "/tmp/x.jsonl"]), 2)


if __name__ == "__main__":
    unittest.main()

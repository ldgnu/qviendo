import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from qviendo.stt import (
    STTCancelled,
    STTError,
    STTNotConfigured,
    engine_status,
    get_stt,
    registry_status,
)
from qviendo.stt.groq import GroqSTT, load_groq_api_key


class FakeResp:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload if payload is not None else {"text": " hola mundo "}
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class TestGroqSTT(unittest.TestCase):
    SECRET = "SECRET_GROQ_KEY_XYZ_123"

    def test_success_multipart_and_output(self):
        calls = []

        def post(url, **kwargs):
            calls.append((url, kwargs))
            return FakeResp(200, {"text": " hola mundo "})

        stt = GroqSTT(api_key=self.SECRET, http_post=post, sleep=lambda s: None)
        text = stt.transcribe(b"RIFFFAKEWAV", language="es")
        self.assertEqual(text, "hola mundo")
        self.assertEqual(len(calls), 1)
        url, kw = calls[0]
        self.assertIn("/audio/transcriptions", url)
        self.assertEqual(kw["headers"]["Authorization"], f"Bearer {self.SECRET}")
        self.assertEqual(kw["data"]["model"], "whisper-large-v3")
        self.assertEqual(kw["data"]["language"], "es")
        self.assertEqual(kw["data"]["response_format"], "json")
        self.assertEqual(kw["data"]["temperature"], "0")
        self.assertEqual(kw["files"]["file"][1], b"RIFFFAKEWAV")
        self.assertIn("timeout", kw)
        self.assertIsNotNone(stt.last_latency_ms)
        self.assertGreaterEqual(stt.last_latency_ms, 0)

    def test_401_no_retry_and_no_key_in_error(self):
        calls = []

        def post(url, **kwargs):
            calls.append(1)
            return FakeResp(401, {"error": f"bad key {self.SECRET}"}, text=self.SECRET)

        stt = GroqSTT(api_key=self.SECRET, http_post=post, sleep=lambda s: None)
        with self.assertRaises(STTError) as cm:
            stt.transcribe(b"WAV")
        self.assertEqual(len(calls), 1)
        msg = str(cm.exception)
        self.assertIn("401", msg)
        self.assertNotIn(self.SECRET, msg)

    def test_429_retries_once_then_success(self):
        responses = [FakeResp(429, {}), FakeResp(200, {"text": "ok"})]
        calls = []
        sleeps = []

        def post(url, **kwargs):
            calls.append(1)
            return responses.pop(0)

        stt = GroqSTT(
            api_key=self.SECRET,
            http_post=post,
            sleep=lambda s: sleeps.append(s),
            retry_backoff=0.02,
        )
        self.assertEqual(stt.transcribe(b"WAV"), "ok")
        self.assertEqual(len(calls), 2)
        self.assertTrue(sleeps)

    def test_500_retries_once_then_raises(self):
        calls = []

        def post(url, **kwargs):
            calls.append(1)
            return FakeResp(500, {})

        stt = GroqSTT(
            api_key=self.SECRET,
            http_post=post,
            sleep=lambda s: None,
            retry_backoff=0.0,
        )
        with self.assertRaises(STTError) as cm:
            stt.transcribe(b"WAV")
        self.assertEqual(len(calls), 2)
        self.assertIn("500", str(cm.exception))
        self.assertNotIn(self.SECRET, str(cm.exception))

    def test_timeout_mapped_without_key(self):
        def post(url, **kwargs):
            raise RuntimeError("timed out talking to server SECRET_GROQ_KEY_XYZ_123")

        stt = GroqSTT(api_key=self.SECRET, http_post=post, sleep=lambda s: None)
        with self.assertRaises(STTError) as cm:
            stt.transcribe(b"WAV")
        msg = str(cm.exception)
        self.assertIn("timeout", msg.lower())
        self.assertNotIn(self.SECRET, msg)

    def test_cancel_during_backoff(self):
        cancel = threading.Event()

        def post(url, **kwargs):
            return FakeResp(429, {})

        def sleep(s):
            cancel.set()

        stt = GroqSTT(
            api_key=self.SECRET,
            http_post=post,
            sleep=sleep,
            retry_backoff=0.05,
        )
        with self.assertRaises(STTCancelled):
            stt.transcribe(b"WAV", cancel_event=cancel)

    def test_missing_key_and_file_key(self):
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing_key"
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}, clear=False):
                with self.assertRaises(STTNotConfigured) as cm:
                    GroqSTT(key_path=missing).transcribe(b"WAV")
                self.assertIn("GROQ_API_KEY", str(cm.exception))
            keyfile = Path(td) / "api_key"
            keyfile.write_text("  SECRET_FILE_KEY  \n", encoding="utf-8")
            keyfile.chmod(0o600)
            seen = {}

            def post(url, **kwargs):
                seen["auth"] = kwargs["headers"]["Authorization"]
                return FakeResp(200, {"text": "ok"})

            with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}, clear=False):
                out = GroqSTT(key_path=keyfile, http_post=post).transcribe(b"WAV")
            self.assertEqual(out, "ok")
            self.assertEqual(seen["auth"], "Bearer SECRET_FILE_KEY")

    def test_max_audio_bytes_rejected_before_http(self):
        called = []

        def post(url, **kwargs):
            called.append(1)
            return FakeResp(200, {"text": "x"})

        stt = GroqSTT(api_key=self.SECRET, max_audio_bytes=10, http_post=post)
        with self.assertRaises(STTError) as cm:
            stt.transcribe(b"x" * 11)
        self.assertIn("demasiado grande", str(cm.exception))
        self.assertEqual(called, [])
        with self.assertRaises(STTError):
            stt.transcribe(b"")

    def test_status_and_registry_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing"
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": "", "QVIENDO_GROQ_KEY_FILE": str(missing)}, clear=False):
                st = engine_status("groq")
            self.assertEqual(st["status"], "not_configured")
            self.assertIn("Groq", st["reason"])
        reg = registry_status()
        self.assertEqual(reg["default"], "groq")
        self.assertEqual(reg["engines"]["freellmapi"]["status"], "disabled")
        self.assertEqual(reg["engines"]["qwen"]["status"], "not_configured")
        self.assertIsInstance(get_stt("groq"), GroqSTT)
        with self.assertRaises(STTNotConfigured):
            get_stt("qwen").transcribe(b"WAV")
        with self.assertRaises(STTNotConfigured):
            get_stt("bogus")


if __name__ == "__main__":
    unittest.main()

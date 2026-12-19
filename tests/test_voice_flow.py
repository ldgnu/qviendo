import io
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from qviendo import cli
from qviendo.audio import AudioError
from qviendo.control import ControlUnavailable, request_daemon
from qviendo.daemon import Daemon
from qviendo.stt import STTCancelled, STTError


class FakeRecorder:
    def __init__(self, *, fail_start=None):
        self.fail_start = fail_start
        self.started = False
        self.stopped = False
        self.cancelled = False
        self.done = threading.Event()
        self.active = False

    def start(self):
        if self.fail_start:
            raise self.fail_start
        self.started = True
        self.active = True

    def wait(self, timeout=None):
        return self.done.wait(timeout=timeout)

    def finish_auto(self):
        self.done.set()

    def stop(self):
        if self.cancelled:
            raise AudioError("grabación cancelada")
        self.stopped = True
        self.active = False
        self.done.set()
        return b"RIFFFAKEWAV"

    def cancel(self):
        self.cancelled = True
        self.active = False
        self.done.set()


class FakeSTT:
    name = "fake"
    model = "fake-whisper"
    last_latency_ms = 1.0

    def __init__(self, text="abrí la terminal", *, exc=None, block=False):
        self.text = text
        self.exc = exc
        self.block = block
        self.calls = []
        self.started = threading.Event()
        self.release = threading.Event()

    def transcribe(self, wav_bytes, language="es", cancel_event=None):
        self.calls.append((wav_bytes, language))
        if self.block:
            self.started.set()
            while not self.release.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise STTCancelled("cancelado")
                time.sleep(0.01)
        if self.exc is not None:
            raise self.exc
        return self.text


class VoiceFakeSession:
    def __init__(self, instruction, daemon, **kwargs):
        self.instruction = instruction
        self.daemon = daemon
        self.session_id = "ses_voice_fake"
        self.running = False
        self.executor = None
        self.state = "IDLE"
        self.run_mode = kwargs.get("mode", "drive")
        self.capture_mode = kwargs.get("capture_mode", "output")

    def start(self):
        info = {
            "session_id": self.session_id,
            "state": "OBSERVING",
            "actions": 0,
            "model_calls": 0,
            "active_model": "fake/model",
            "last_error": None,
            "reason": None,
        }
        self.daemon._on_session_state("OBSERVING", info)
        self.daemon._on_session_state("DONE", {**info, "state": "DONE", "reason": "done"})
        self.state = "DONE"

    def stop(self, reason="stop"):
        self.state = "ABORTED"

    def resume(self):
        return True

    def is_running(self):
        return False


class FakeOverlay:
    def __init__(self):
        self.states = []
        self.notifies = []
        self.panel_calls = []

    def ping(self, timeout=None):
        return True

    def show_panel(self, timeout=None):
        self.panel_calls.append("show_panel")
        return True

    def hide_panel(self, timeout=None):
        self.panel_calls.append("hide_panel")
        return True

    def state(self, timeout=None, **fields):
        self.states.append(dict(fields))
        return True

    def notify(self, kind, timeout=None):
        self.notifies.append(kind)
        return True

    def request_confirm(self, *a, **k):
        return "approve"


class TestVoiceFlow(unittest.TestCase):
    def _start(self, *, stt=None, recorder_factory=None, allow_no_evdev=True):
        td = tempfile.TemporaryDirectory()
        env_patch = mock.patch.dict(
            os.environ,
            {
                "XDG_STATE_HOME": td.name,
                "XDG_CONFIG_HOME": td.name,
                "QVIENDO_VOICE_MODE": "",
            },
            clear=False,
        )
        env_patch.start()
        sock = Path(td.name) / "control.sock"
        overlay = FakeOverlay()
        created = []
        recorders = []

        def factory(instruction, daemon, **kwargs):
            created.append(VoiceFakeSession(instruction, daemon, **kwargs))
            return created[-1]

        def rec_factory():
            r = FakeRecorder() if recorder_factory is None else recorder_factory()
            recorders.append(r)
            return r

        daemon = Daemon(
            sock_path=sock,
            session_factory=factory,
            enable_human_input=False,
            allow_no_evdev=allow_no_evdev,
            overlay_client=overlay,
            recorder_factory=rec_factory,
            stt=stt or FakeSTT(),
        )
        thread = threading.Thread(target=daemon.serve_forever, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                request_daemon("status", timeout=0.2, sock_path=sock)
                break
            except ControlUnavailable:
                time.sleep(0.02)
        else:
            self.fail("daemon did not start")

        def cleanup():
            daemon._stop_event.set()
            thread.join(timeout=1.5)
            env_patch.stop()
            td.cleanup()

        return daemon, sock, created, recorders, overlay, cleanup

    def _wait(self, pred, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def test_mode_toggle_persists_and_voice_toggle_records_transcribes_launches_do(self):
        daemon, sock, created, recorders, overlay, cleanup = self._start()
        try:
            st = request_daemon("status", sock_path=sock)
            self.assertEqual(st["mode"], "text")
            hk = request_daemon("hotkey", sock_path=sock, arg="mode")
            self.assertTrue(hk["ok"])
            self.assertEqual(hk["mode"], "voice")
            mode_file = Path(os.environ["XDG_STATE_HOME"]) / "qviendo" / "voice_mode.json"
            self.assertTrue(mode_file.is_file())
            self.assertEqual(json.loads(mode_file.read_text())["mode"], "voice")
            self.assertEqual(overlay.states[-1].get("mode"), "voice")

            r = request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(r["ok"])
            self.assertEqual(r.get("voice"), "listening")
            self.assertTrue(self._wait(lambda: len(recorders) == 1 and recorders[0].started))
            rec = recorders[0]
            st = request_daemon("status", sock_path=sock)
            self.assertTrue(st["listening"])
            self.assertFalse(st["transcribing"])
            self.assertEqual(st["mode"], "voice")
            self.assertEqual(st["state"], "LISTENING")
            self.assertTrue(any(s.get("listening") is True for s in overlay.states))

            r2 = request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(r2["ok"])
            self.assertTrue(self._wait(lambda: len(created) == 1))
            self.assertTrue(rec.stopped)
            self.assertEqual(created[0].instruction, "abrí la terminal")
            st = request_daemon("status", sock_path=sock)
            self.assertFalse(st["listening"])
            self.assertFalse(st["transcribing"])
            self.assertEqual(st["transcript"], "abrí la terminal")
            # privacy: transcript not persisted into state dir logs
            for p in Path(os.environ["XDG_STATE_HOME"]).rglob("*"):
                if p.is_file():
                    self.assertNotIn("abrí la terminal", p.read_text(errors="replace"))
        finally:
            cleanup()

    def test_auto_silence_finishes_and_launches_session(self):
        stt = FakeSTT("cerrá la ventana")
        daemon, sock, created, recorders, overlay, cleanup = self._start(stt=stt)
        try:
            request_daemon("hotkey", sock_path=sock, arg="mode")
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(self._wait(lambda: len(recorders) == 1 and recorders[0].started))
            recorders[0].finish_auto()
            self.assertTrue(self._wait(lambda: len(created) == 1))
            self.assertEqual(created[0].instruction, "cerrá la ventana")
            self.assertEqual(stt.calls[0][0], b"RIFFFAKEWAV")
            self.assertEqual(stt.calls[0][1], "es")
            self.assertTrue(recorders[0].stopped)
        finally:
            cleanup()

    def test_stop_cancels_recording_without_session(self):
        daemon, sock, created, recorders, overlay, cleanup = self._start()
        try:
            request_daemon("hotkey", sock_path=sock, arg="mode")
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(self._wait(lambda: len(recorders) == 1 and recorders[0].started))
            rep = request_daemon("stop", sock_path=sock)
            self.assertTrue(rep["ok"])
            self.assertTrue(rep.get("voice_cancelled"))
            self.assertTrue(recorders[0].cancelled)
            self.assertFalse(recorders[0].stopped)
            st = request_daemon("status", sock_path=sock)
            self.assertFalse(st["listening"])
            self.assertFalse(st["transcribing"])
            self.assertEqual(created, [])
        finally:
            cleanup()

    def test_stop_cancels_inflight_transcription(self):
        stt = FakeSTT("nunca", block=True)
        daemon, sock, created, recorders, overlay, cleanup = self._start(stt=stt)
        try:
            request_daemon("hotkey", sock_path=sock, arg="mode")
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(self._wait(lambda: len(recorders) == 1 and recorders[0].started))
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(stt.started.wait(2.0))
            st = request_daemon("status", sock_path=sock)
            self.assertTrue(st["transcribing"])
            rep = request_daemon("stop", sock_path=sock)
            self.assertTrue(rep["ok"])
            self.assertTrue(self._wait(lambda: not request_daemon("status", sock_path=sock)["transcribing"]))
            self.assertEqual(created, [])
            st = request_daemon("status", sock_path=sock)
            self.assertFalse(st["listening"])
            self.assertFalse(st["transcribing"])
        finally:
            cleanup()

    def test_stt_error_and_recorder_error_do_not_crash(self):
        stt = FakeSTT(exc=STTError("Groq timeout al transcribir"))
        daemon, sock, created, recorders, overlay, cleanup = self._start(stt=stt)
        try:
            request_daemon("hotkey", sock_path=sock, arg="mode")
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(self._wait(lambda: len(recorders) == 1 and recorders[0].started))
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(self._wait(lambda: "Groq timeout" in (request_daemon("status", sock_path=sock).get("last_error") or "")))
            st = request_daemon("status", sock_path=sock)
            self.assertFalse(st["listening"])
            self.assertFalse(st["transcribing"])
            self.assertEqual(created, [])
            self.assertTrue(request_daemon("status", sock_path=sock)["ok"])
        finally:
            cleanup()

        # recorder start failure (missing pw-record) returns clear error
        def bad_factory():
            return FakeRecorder(fail_start=AudioError("pw-record no encontrado"))

        daemon2, sock2, created2, recs2, overlay2, cleanup2 = self._start(recorder_factory=bad_factory)
        try:
            request_daemon("hotkey", sock_path=sock2, arg="mode")
            rep = request_daemon("hotkey", sock_path=sock2, arg="toggle")
            self.assertFalse(rep["ok"])
            self.assertIn("pw-record", rep.get("error", ""))
            st = request_daemon("status", sock_path=sock2)
            self.assertFalse(st["listening"])
            self.assertIn("pw-record", st.get("last_error", ""))
            self.assertTrue(request_daemon("status", sock_path=sock2)["ok"])
        finally:
            cleanup2()

    def test_text_mode_toggle_does_not_record_and_mode_switch_cancels_voice(self):
        daemon, sock, created, recorders, overlay, cleanup = self._start()
        try:
            # text mode toggle shows/focuses panel then hides it, never records
            r = request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(r["ok"])
            self.assertEqual(r.get("panel"), "shown")
            self.assertEqual(overlay.panel_calls, ["show_panel"])
            r_hide = request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(r_hide["ok"])
            self.assertEqual(r_hide.get("panel"), "hidden")
            self.assertEqual(overlay.panel_calls, ["show_panel", "hide_panel"])
            self.assertNotIn("listening", [k for k, v in r.items() if v is True and k == "listening"])
            self.assertEqual(recorders, [])
            request_daemon("hotkey", sock_path=sock, arg="toggle")  # show again for later?
            # start voice then switch mode -> cancels recording
            request_daemon("hotkey", sock_path=sock, arg="mode")
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(self._wait(lambda: len(recorders) == 1 and recorders[0].started))
            rep = request_daemon("hotkey", sock_path=sock, arg="mode")
            self.assertEqual(rep["mode"], "text")
            self.assertTrue(self._wait(lambda: recorders[0].cancelled))
            self.assertFalse(request_daemon("status", sock_path=sock)["listening"])
        finally:
            cleanup()


class StubbornSTT:
    """Ignores cancel_event and blocks until release (stale worker test)."""

    name = "stubborn"
    last_latency_ms = 1.0

    def __init__(self, text="transcript viejo", *, exc=None):
        self.text = text
        self.exc = exc
        self.calls = 0
        self.started = threading.Event()
        self.release = threading.Event()

    def transcribe(self, wav_bytes, language="es", cancel_event=None):
        self.calls += 1
        self.started.set()
        self.release.wait(5.0)
        if self.exc is not None:
            raise self.exc
        return self.text


class TestVoiceGenerationRegression(unittest.TestCase):
    def _start(self, stt):
        td = tempfile.TemporaryDirectory()
        env_patch = mock.patch.dict(
            os.environ,
            {
                "XDG_STATE_HOME": td.name,
                "XDG_CONFIG_HOME": td.name,
                "QVIENDO_VOICE_MODE": "",
            },
            clear=False,
        )
        env_patch.start()
        sock = Path(td.name) / "control.sock"
        overlay = FakeOverlay()
        created = []
        recorders = []

        def factory(instruction, daemon, **kwargs):
            s = VoiceFakeSession(instruction, daemon, **kwargs)
            created.append(s)
            return s

        def rec_factory():
            r = FakeRecorder()
            recorders.append(r)
            return r

        daemon = Daemon(
            sock_path=sock,
            session_factory=factory,
            enable_human_input=False,
            allow_no_evdev=True,
            overlay_client=overlay,
            recorder_factory=rec_factory,
            stt=stt,
        )
        thread = threading.Thread(target=daemon.serve_forever, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                request_daemon("status", timeout=0.2, sock_path=sock)
                break
            except ControlUnavailable:
                time.sleep(0.02)
        else:
            raise AssertionError("daemon did not start")

        def cleanup():
            daemon._stop_event.set()
            thread.join(timeout=1.5)
            env_patch.stop()
            td.cleanup()

        return sock, created, recorders, cleanup

    def _wait(self, pred, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def _start_blocked_old_job(self, stt):
        sock, created, recorders, cleanup = self._start(stt)
        request_daemon("hotkey", sock_path=sock, arg="mode")
        request_daemon("hotkey", sock_path=sock, arg="toggle")
        assert self._wait(lambda: len(recorders) == 1 and recorders[0].started)
        request_daemon("hotkey", sock_path=sock, arg="toggle")
        assert stt.started.wait(2.0)
        assert self._wait(lambda: request_daemon("status", sock_path=sock)["transcribing"])
        return sock, created, recorders, cleanup

    def test_stale_stt_ignoring_cancel_cannot_overwrite_new_job_or_start_session(self):
        stt = StubbornSTT("transcript viejo")
        sock, created, recorders, cleanup = self._start_blocked_old_job(stt)
        try:
            t0 = time.monotonic()
            rep = request_daemon("stop", sock_path=sock)
            elapsed = time.monotonic() - t0
            self.assertTrue(rep["ok"])
            self.assertTrue(rep.get("voice_cancelled"))
            self.assertLess(elapsed, 0.8)  # stop must not wait for blocked worker
            st = request_daemon("status", sock_path=sock)
            self.assertFalse(st["listening"])
            self.assertFalse(st["transcribing"])
            self.assertEqual(created, [])

            # new recording starts while old worker is still blocked in STT
            r = request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(r["ok"])
            self.assertTrue(self._wait(lambda: len(recorders) == 2 and recorders[1].started))
            st = request_daemon("status", sock_path=sock)
            self.assertTrue(st["listening"])
            self.assertFalse(st["transcribing"])
            self.assertIsNone(st.get("last_error"))
            self.assertEqual(recorders[1].started, True)

            # release old STT result: must be discarded entirely
            stt.release.set()
            time.sleep(0.35)
            self.assertEqual(created, [])  # old transcript must NOT start a session
            st = request_daemon("status", sock_path=sock)
            self.assertTrue(st["listening"])
            self.assertFalse(st["transcribing"])
            self.assertIsNone(st.get("last_error"))
            self.assertIsNone(st.get("transcript"))
            self.assertFalse(recorders[1].cancelled)
        finally:
            cleanup()

    def test_stale_stt_error_does_not_contaminate_new_job_last_error(self):
        stt = StubbornSTT(exc=STTError("viejo error"))
        sock, created, recorders, cleanup = self._start_blocked_old_job(stt)
        try:
            request_daemon("stop", sock_path=sock)
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(self._wait(lambda: len(recorders) == 2 and recorders[1].started))
            st = request_daemon("status", sock_path=sock)
            self.assertIsNone(st.get("last_error"))
            stt.release.set()
            time.sleep(0.3)
            st = request_daemon("status", sock_path=sock)
            self.assertTrue(st["listening"])
            self.assertIsNone(st.get("last_error"))
            self.assertEqual(created, [])
        finally:
            cleanup()

    def test_normal_cooperative_cancel_worker_still_stops_fast(self):
        stt = FakeSTT("nunca", block=True)
        sock, created, recorders, cleanup = self._start(stt)
        try:
            request_daemon("hotkey", sock_path=sock, arg="mode")
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(self._wait(lambda: len(recorders) == 1 and recorders[0].started))
            request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(stt.started.wait(2.0))
            t0 = time.monotonic()
            rep = request_daemon("stop", sock_path=sock)
            self.assertLess(time.monotonic() - t0, 0.8)
            self.assertTrue(rep.get("voice_cancelled"))
            self.assertTrue(self._wait(lambda: not request_daemon("status", sock_path=sock)["transcribing"]))
            self.assertEqual(created, [])
        finally:
            cleanup()


class PausedVoiceSession:
    def __init__(self, instruction, daemon, **kwargs):
        self.instruction = instruction
        self.daemon = daemon
        self.session_id = "ses_paused_fake"
        self.running = False
        self.state = "IDLE"
        self.executor = None
        self.stopped_reason = None
        self.resume_calls = 0
        self._stop = threading.Event()
        self._resume = threading.Event()
        self._thread = None

    def _info(self, state, reason=None):
        return {
            "session_id": self.session_id,
            "state": state,
            "actions": 0,
            "model_calls": 0,
            "active_model": "fake/model",
            "last_error": None,
            "reason": reason,
        }

    def start(self):
        self.running = True
        self.state = "PAUSED_HUMAN"
        self.daemon._on_session_state("PAUSED_HUMAN", self._info("PAUSED_HUMAN", "human_activity"))
        t = threading.Thread(target=self._wait, daemon=True)
        self._thread = t
        t.start()

    def _wait(self):
        while not self._stop.is_set():
            if self._resume.is_set():
                self._resume.clear()
                self.state = "OBSERVING"
                self.daemon._on_session_state("OBSERVING", self._info("OBSERVING"))
            time.sleep(0.01)
        self.running = False
        self.state = "ABORTED"
        self.daemon._on_session_state(
            "ABORTED", self._info("ABORTED", self.stopped_reason or "stopped")
        )

    def stop(self, reason="stop"):
        self.stopped_reason = reason
        self.running = False
        self._stop.set()

    def resume(self):
        self.resume_calls += 1
        self._resume.set()
        return True

    def is_running(self):
        return self.running

    def notify_human_activity(self, source=""):
        return True

    def notify_double_esc(self):
        self.stop("double_esc")


class TestVoicePauseUX(unittest.TestCase):
    def _start(self):
        td = tempfile.TemporaryDirectory()
        env_patch = mock.patch.dict(
            os.environ,
            {
                "XDG_STATE_HOME": td.name,
                "XDG_CONFIG_HOME": td.name,
                "QVIENDO_VOICE_MODE": "",
            },
            clear=False,
        )
        env_patch.start()
        sock = Path(td.name) / "control.sock"
        overlay = FakeOverlay()
        created = []
        recorders = []

        def factory(instruction, daemon, **kwargs):
            s = PausedVoiceSession(instruction, daemon, **kwargs)
            created.append(s)
            return s

        def rec_factory():
            r = FakeRecorder()
            recorders.append(r)
            return r

        daemon = Daemon(
            sock_path=sock,
            session_factory=factory,
            enable_human_input=False,
            allow_no_evdev=True,
            overlay_client=overlay,
            recorder_factory=rec_factory,
            stt=FakeSTT(),
        )
        thread = threading.Thread(target=daemon.serve_forever, daemon=True)
        thread.start()
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                request_daemon("status", timeout=0.2, sock_path=sock)
                break
            except ControlUnavailable:
                time.sleep(0.02)
        else:
            raise AssertionError("daemon did not start")

        def cleanup():
            daemon._stop_event.set()
            thread.join(timeout=1.5)
            env_patch.stop()
            td.cleanup()

        return sock, created, recorders, overlay, cleanup

    def _wait(self, pred, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def test_pause_human_then_voice_toggle_aborts_old_and_starts_listening(self):
        sock, created, recorders, overlay, cleanup = self._start()
        try:
            r = request_daemon("do", sock_path=sock, instruction="orden vieja")
            self.assertTrue(r["ok"])
            self.assertTrue(self._wait(lambda: request_daemon("status", sock_path=sock)["state"] == "PAUSED_HUMAN"))
            self.assertEqual(len(created), 1)
            old = created[0]
            request_daemon("hotkey", sock_path=sock, arg="mode")
            rep = request_daemon("hotkey", sock_path=sock, arg="toggle")
            self.assertTrue(rep["ok"])
            self.assertEqual(rep.get("voice"), "listening")
            self.assertEqual(rep.get("state"), "LISTENING")
            self.assertTrue(self._wait(lambda: len(recorders) == 1 and recorders[0].started))
            self.assertEqual(old.stopped_reason, "voice_new_order")
            self.assertTrue(self._wait(lambda: old.state == "ABORTED"))
            st = request_daemon("status", sock_path=sock)
            self.assertTrue(st["listening"])
            self.assertEqual(st["mode"], "voice")
            self.assertEqual(len(created), 1)  # no new action session until transcript
        finally:
            cleanup()

    def test_resume_still_available_for_paused_session(self):
        sock, created, recorders, overlay, cleanup = self._start()
        try:
            request_daemon("do", sock_path=sock, instruction="pausada")
            self.assertTrue(self._wait(lambda: len(created) == 1 and created[0].running))
            self.assertTrue(self._wait(lambda: request_daemon("status", sock_path=sock)["state"] == "PAUSED_HUMAN"))
            rep = request_daemon("resume", sock_path=sock)
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["resumed"])
            self.assertEqual(created[0].resume_calls, 1)
            self.assertTrue(self._wait(lambda: request_daemon("status", sock_path=sock)["state"] == "OBSERVING"))
        finally:
            cleanup()


class TestVoiceCLI(unittest.TestCase):
    def test_cli_transcribe_success_and_errors(self):
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "a.wav"
            wav.write_bytes(b"RIFFDATA")

            class FakeStt:
                name = "groq"
                model = "whisper-large-v3"
                last_latency_ms = 12.3

                def transcribe(self, data, language="es"):
                    assert data == b"RIFFDATA"
                    assert language == "es"
                    return "hola qviendo"

            buf = io.StringIO()
            with mock.patch("qviendo.stt.get_stt", return_value=FakeStt()):
                with redirect_stdout(buf):
                    rc = cli.main(["transcribe", str(wav)])
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertEqual(out["text"], "hola qviendo")
            self.assertEqual(out["engine"], "groq")

            with redirect_stdout(io.StringIO()):
                rc2 = cli.main(["transcribe", str(Path(td) / "missing.wav")])
            self.assertEqual(rc2, 2)

            class BadStt:
                def transcribe(self, *a, **k):
                    raise STTError("Groq rechazó (HTTP 401)")

            buf2 = io.StringIO()
            with mock.patch("qviendo.stt.get_stt", return_value=BadStt()):
                with redirect_stdout(buf2):
                    rc3 = cli.main(["transcribe", str(wav)])
            self.assertEqual(rc3, 1)
            self.assertIn("401", json.loads(buf2.getvalue())["error"])

    def test_cli_listen_mocked_and_run_sends_do(self):
        instances = []

        class FakeRecorder:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.started = False
                self.stopped = False
                instances.append(self)

            def start(self):
                self.started = True

            def wait(self, timeout=None):
                return True

            def stop(self):
                self.stopped = True
                return b"RIFFWAV"

            def cancel(self):
                pass

        class FakeStt:
            name = "groq"
            last_latency_ms = 1.0

            def transcribe(self, data, language="es", cancel_event=None):
                assert data == b"RIFFWAV"
                return "abrí el navegador"

        buf = io.StringIO()
        err = io.StringIO()
        with mock.patch("qviendo.audio.AudioRecorder", FakeRecorder):
            with mock.patch("qviendo.stt.get_stt", return_value=FakeStt()):
                with mock.patch("qviendo.cli.request_daemon", return_value={"ok": True, "accepted": True}) as req:
                    with redirect_stdout(buf), redirect_stderr(err):
                        rc = cli.main(["listen", "--max-secs", "99", "--run"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["text"], "abrí el navegador")
        self.assertTrue(out["sent_do"])
        self.assertLessEqual(instances[0].kwargs["max_seconds"], 20.0)
        req.assert_called_once()
        self.assertEqual(req.call_args.kwargs["instruction"], "abrí el navegador")

        buf2 = io.StringIO()
        with mock.patch("qviendo.audio.AudioRecorder", FakeRecorder):
            with mock.patch("qviendo.stt.get_stt", return_value=FakeStt()):
                with mock.patch("qviendo.cli.request_daemon", side_effect=ControlUnavailable("no daemon")):
                    with redirect_stdout(buf2), redirect_stderr(io.StringIO()):
                        rc2 = cli.main(["listen", "--run"])
        self.assertEqual(rc2, 1)
        self.assertFalse(json.loads(buf2.getvalue())["ok"])

    def test_cli_transcribe_rejects_oversize_before_read(self):
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "big.wav"
            wav.write_bytes(b"x" * 11)
            buf = io.StringIO()
            with mock.patch("qviendo.stt.groq.MAX_AUDIO_BYTES", 10):
                with mock.patch("qviendo.stt.get_stt") as get_stt:
                    with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("must not read")):
                        with redirect_stdout(buf):
                            rc = cli.main(["transcribe", str(wav)])
            self.assertEqual(rc, 2)
            out = json.loads(buf.getvalue())
            self.assertFalse(out["ok"])
            self.assertIn("demasiado grande", out["error"])
            get_stt.assert_not_called()

    def test_cli_listen_keyboard_interrupt_during_transcribe_clean(self):
        class FakeRecorder:
            def __init__(self, **kwargs):
                pass

            def start(self):
                pass

            def wait(self, timeout=None):
                return True

            def stop(self):
                return b"RIFFWAV"

            def cancel(self):
                pass

        class InterruptedStt:
            def transcribe(self, data, language="es", cancel_event=None):
                raise KeyboardInterrupt()

        buf = io.StringIO()
        with mock.patch("qviendo.audio.AudioRecorder", FakeRecorder):
            with mock.patch("qviendo.stt.get_stt", return_value=InterruptedStt()):
                with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                    rc = cli.main(["listen"])
        self.assertEqual(rc, 130)
        out = json.loads(buf.getvalue())
        self.assertFalse(out["ok"])
        self.assertIn("cancelada", out["error"])


if __name__ == "__main__":
    unittest.main()

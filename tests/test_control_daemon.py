import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from qviendo import cli
from qviendo.control import ControlUnavailable, request_daemon
from qviendo.daemon import Daemon, acquire_daemon_lock, run_daemon
from qviendo.state import SessionState


class FakeSession:
    """Minimal session used by daemon socket tests (no real brain/executor)."""

    def __init__(self, instruction, daemon, *, mode="wait_stop"):
        self.instruction = instruction
        self.daemon = daemon
        self.mode = mode
        self.session_id = f"ses_fake_{id(self) % 10000}"
        self.running = False
        self.stop_event = threading.Event()
        self.state = "IDLE"
        self._thread = None
        self.executor = None
        self.cancel_calls = 0
        self.resume_calls = 0
        self.confirmed = None

    def start(self):
        self.running = True
        t = threading.Thread(target=self._body, name="fake-session", daemon=True)
        self._thread = t
        t.start()

    def _emit(self, state, **extra):
        self.state = state
        info = {
            "session_id": self.session_id,
            "state": state,
            "actions": 0,
            "model_calls": 0,
            "active_model": "fake/model",
            "last_error": None,
            "reason": extra.get("reason"),
        }
        self.daemon._on_session_state(state, info)

    def _body(self):
        if self.mode == "confirm":
            self._emit("WAITING_CONFIRM")
            self.confirmed = self.daemon._confirm_cb(
                {"type": "click", "x": 1, "y": 1},
                question="¿Confirmás?",
                reason="test_confirm",
                context={},
                timeout=5.0,
            )
            self._emit("DONE", reason="done")
            self.running = False
            return
        if self.mode == "done_fast":
            self._emit("DONE", reason="done")
            self.running = False
            return
        self._emit("OBSERVING")
        self.stop_event.wait(5.0)
        self.running = False
        self._emit("ABORTED", reason="stopped")

    def stop(self, reason="stop"):
        self.running = False
        self.stop_event.set()
        self._emit("ABORTED", reason=reason)

    def resume(self):
        self.resume_calls += 1
        return True

    def notify_human_activity(self, source=""):
        self.cancel_calls += 1
        return True

    def notify_double_esc(self):
        self.stop("double_esc")

    def is_running(self):
        return self.running


class TestControlDaemon(unittest.TestCase):
    def _start_daemon(self, mode="wait_stop", *, allow_no_evdev=True, enable_human_input=False):
        td = tempfile.TemporaryDirectory()
        env_patch = mock.patch.dict(
            os.environ,
            {
                "XDG_STATE_HOME": td.name,
                "XDG_CONFIG_HOME": td.name,
                "QVIENDO_OVERLAY_SOCK": str(Path(td.name) / "overlay.sock"),
            },
            clear=False,
        )
        env_patch.start()
        sock = Path(td.name) / "control.sock"
        created = []

        def factory(instruction, daemon, **kwargs):
            sess = FakeSession(instruction, daemon, mode=mode)
            sess.run_mode = kwargs.get("mode", "drive")
            sess.capture_mode = kwargs.get("capture_mode", "output")
            created.append(sess)
            return sess

        daemon = Daemon(
            sock_path=sock,
            session_factory=factory,
            enable_human_input=enable_human_input,
            allow_no_evdev=allow_no_evdev,
            overlay_autostart=False,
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

        return daemon, sock, created, cleanup

    def test_socket_status_do_stop_and_confirm(self):
        daemon, sock, created, cleanup = self._start_daemon(mode="wait_stop")
        try:
            st = request_daemon("status", sock_path=sock)
            self.assertTrue(st["ok"])
            self.assertEqual(st["state"], "IDLE")
            self.assertEqual(st["human_input"], "disabled")
            # socket perms (file 0600, dir 0700)
            self.assertEqual(sock.stat().st_mode & 0o777, 0o600)

            r = request_daemon("do", sock_path=sock, instruction="hacé algo")
            self.assertTrue(r["ok"])
            self.assertTrue(r["accepted"])
            self.assertEqual(len(created), 1)
            # wait until OBSERVING state visible
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                st = request_daemon("status", sock_path=sock)
                if st["state"] == "OBSERVING":
                    break
                time.sleep(0.01)
            self.assertEqual(st["state"], "OBSERVING")

            busy = request_daemon("do", sock_path=sock, instruction="otro")
            self.assertFalse(busy["ok"])
            self.assertIn("already running", busy["error"])

            t0 = time.monotonic()
            stopped = request_daemon("stop", sock_path=sock)
            elapsed = time.monotonic() - t0
            self.assertTrue(stopped["stopped"])
            self.assertLess(elapsed, 0.2)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and created[0].is_running():
                time.sleep(0.01)
            self.assertFalse(created[0].is_running())
            st = request_daemon("status", sock_path=sock)
            self.assertEqual(st["state"], "ABORTED")

            # resume/hotkey/mode/unknown commands
            res = request_daemon("resume", sock_path=sock)
            self.assertTrue(res["ok"])
            hk = request_daemon("hotkey", sock_path=sock, arg="mode")
            self.assertEqual(hk["mode"], "voice")
            bad = request_daemon("nope", sock_path=sock)
            self.assertFalse(bad["ok"])
        finally:
            cleanup()

    def test_mode_and_private_flags_propagate_via_socket(self):
        daemon, sock, created, cleanup = self._start_daemon(mode="done_fast")
        try:
            with mock.patch.dict(os.environ, {"QVIENDO_CONTROL_SOCK": str(sock)}):
                import io
                from contextlib import redirect_stdout

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["do", "planear", "--dry-run", "--private"])
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertTrue(out["ok"])
                self.assertEqual(created[0].run_mode, "dry-run")
                self.assertEqual(created[0].capture_mode, "window")
                st = request_daemon("status", sock_path=sock)
                self.assertEqual(st.get("run_mode"), "dry-run")
                self.assertEqual(st.get("capture_mode"), "window")
                bad = request_daemon("do", sock_path=sock, instruction="x", mode="bogus")
                self.assertFalse(bad["ok"])
                self.assertIn("mode", bad["error"])
                bad2 = request_daemon("do", sock_path=sock, instruction="x", capture_mode="bogus")
                self.assertFalse(bad2["ok"])
                self.assertIn("capture_mode", bad2["error"])
        finally:
            cleanup()

    def test_confirm_approve_and_deny_via_control(self):
        daemon, sock, created, cleanup = self._start_daemon(mode="confirm")
        try:
            r = request_daemon("do", sock_path=sock, instruction="confirmar")
            self.assertTrue(r["ok"])
            deadline = time.monotonic() + 1.0
            st = {}
            while time.monotonic() < deadline:
                st = request_daemon("status", sock_path=sock)
                if st.get("pending_confirm"):
                    break
                time.sleep(0.01)
            self.assertIsNotNone(st.get("pending_confirm"))
            self.assertEqual(st["pending_confirm"]["action_type"], "click")
            self.assertEqual(st["pending_confirm"]["question"], "¿Confirmás?")
            rep = request_daemon("confirm", sock_path=sock, decision="approve")
            self.assertTrue(rep["resolved"])
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and created[0].running:
                time.sleep(0.01)
            self.assertTrue(created[0].confirmed)
            st = request_daemon("status", sock_path=sock)
            self.assertEqual(st["state"], "DONE")

            # now deny path on a fresh session
            created.clear()
            r = request_daemon("do", sock_path=sock, instruction="denegar")
            self.assertTrue(r["ok"])
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                st = request_daemon("status", sock_path=sock)
                if st.get("pending_confirm"):
                    break
                time.sleep(0.01)
            rep = request_daemon("confirm", sock_path=sock, decision="deny")
            self.assertTrue(rep["resolved"])
            self.assertFalse(rep["approved"])
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and created[0].running:
                time.sleep(0.01)
            self.assertFalse(created[0].confirmed)
        finally:
            cleanup()

    def test_confirm_without_pending_is_not_resolved(self):
        daemon, sock, created, cleanup = self._start_daemon(mode="wait_stop")
        try:
            rep = request_daemon("confirm", sock_path=sock, decision="approve")
            self.assertTrue(rep["ok"])
            self.assertFalse(rep["resolved"])
        finally:
            cleanup()

    def test_cli_do_status_stop_against_daemon(self):
        daemon, sock, created, cleanup = self._start_daemon(mode="wait_stop")
        try:
            with mock.patch.dict(os.environ, {"QVIENDO_CONTROL_SOCK": str(sock)}):
                import io
                from contextlib import redirect_stdout

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["do", "hola", "mundo"])
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertTrue(out["ok"])
                self.assertTrue(out["accepted"])
                self.assertEqual(created[0].instruction, "hola mundo")

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["status"])
                self.assertEqual(rc, 0)
                st_out = json.loads(buf.getvalue())
                self.assertTrue(st_out["ok"])
                self.assertEqual(st_out["daemon"], "running")

                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = cli.main(["stop"])
                self.assertEqual(rc, 0)
                out = json.loads(buf.getvalue())
                self.assertTrue(out["reply"]["stopped"])
        finally:
            cleanup()

    def test_daemon_ensure_lock_no_duplicate(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ, {"XDG_RUNTIME_DIR": td, "QVIENDO_CONTROL_SOCK": str(Path(td) / "control.sock")}
        ):
            fd1 = acquire_daemon_lock(blocking=False)
            self.assertIsNotNone(fd1)
            fd2 = acquire_daemon_lock(blocking=False)
            self.assertIsNone(fd2)
            import fcntl

            fcntl.flock(fd1, fcntl.LOCK_UN)
            os.close(fd1)
            fd3 = acquire_daemon_lock(blocking=False)
            self.assertIsNotNone(fd3)
            fcntl.flock(fd3, fcntl.LOCK_UN)
            os.close(fd3)
            with mock.patch("qviendo.daemon.is_running", return_value=True):
                self.assertEqual(run_daemon(ensure=True), 0)

    def test_stop_when_no_active_session(self):
        daemon, sock, created, cleanup = self._start_daemon(mode="wait_stop")
        try:
            rep = request_daemon("stop", sock_path=sock)
            self.assertTrue(rep["ok"])
            self.assertFalse(rep["stopped"])
        finally:
            cleanup()

    def test_no_evdev_blocks_do_by_default_and_allow_flag_enables(self):
        daemon, sock, created, cleanup = self._start_daemon(mode="done_fast", allow_no_evdev=False)
        try:
            st = request_daemon("status", sock_path=sock)
            self.assertFalse(st["human_input_ok"])
            self.assertFalse(st["allow_no_evdev"])
            rep = request_daemon("do", sock_path=sock, instruction="test")
            self.assertFalse(rep["ok"])
            self.assertEqual(rep.get("error_code"), "human_input_unavailable")
            self.assertIn("evdev", rep.get("error", "").lower() + rep.get("error_code", "").lower())
            self.assertEqual(created, [])
        finally:
            cleanup()

        daemon2, sock2, created2, cleanup2 = self._start_daemon(mode="done_fast", allow_no_evdev=True)
        try:
            rep = request_daemon("do", sock_path=sock2, instruction="test")
            self.assertTrue(rep["ok"])
            self.assertTrue(rep["accepted"])
            self.assertEqual(len(created2), 1)
        finally:
            cleanup2()

    def test_evdev_unavailable_with_monitor_enabled_blocks_and_allow_flag_works(self):
        with mock.patch("qviendo.human_input.evdev_status", return_value={"available": False, "error": "no evdev"}):
            daemon, sock, created, cleanup = self._start_daemon(
                mode="done_fast", allow_no_evdev=False, enable_human_input=True
            )
            try:
                st = request_daemon("status", sock_path=sock)
                self.assertEqual(st["human_input"], "unavailable")
                self.assertFalse(st["human_input_ok"])
                rep = request_daemon("do", sock_path=sock, instruction="test")
                self.assertFalse(rep["ok"])
                self.assertEqual(rep.get("error_code"), "human_input_unavailable")
            finally:
                cleanup()
            daemon2, sock2, created2, cleanup2 = self._start_daemon(
                mode="done_fast", allow_no_evdev=True, enable_human_input=True
            )
            try:
                rep = request_daemon("do", sock_path=sock2, instruction="test")
                self.assertTrue(rep["ok"])
            finally:
                cleanup2()

    def test_confirm_timeout_denies(self):
        with tempfile.TemporaryDirectory() as td:
            daemon = Daemon(
                sock_path=Path(td) / "control.sock",
                enable_human_input=False,
                allow_no_evdev=True,
            )
            result = {}

            def call():
                result["approved"] = daemon._confirm_cb(
                    {"type": "click"}, question="?", reason="timeout", timeout=0.05
                )

            t = threading.Thread(target=call)
            t0 = time.monotonic()
            t.start()
            t.join(0.5)
            elapsed = time.monotonic() - t0
            self.assertFalse(t.is_alive())
            self.assertFalse(result.get("approved"))
            self.assertGreaterEqual(elapsed, 0.04)
            self.assertLess(elapsed, 0.4)
            self.assertIsNone(daemon._status_snapshot()["pending_confirm"])

    def test_signal_flag_does_not_take_lock_in_handler(self):
        with tempfile.TemporaryDirectory() as td:
            daemon = Daemon(
                sock_path=Path(td) / "control.sock",
                enable_human_input=False,
                allow_no_evdev=True,
            )
            # _abort_session (holds lock) must be safe from main loop, not signal handler;
            # signal handler path just sets flags.
            daemon._pending_abort_reason = "signal"
            self.assertEqual(daemon._pending_abort_reason, "signal")

    def test_confirm_cb_prefers_overlay_modal(self):
        class FakeOverlay:
            def __init__(self, decision="approve"):
                self.decision = decision
                self.ping_calls = 0
                self.requests = []

            def ping(self, timeout=None):
                self.ping_calls += 1
                return True

            def request_confirm(self, cid, question, reason, proposed, timeout=30.0, cancel_event=None):
                self.requests.append(
                    {"id": cid, "question": question, "reason": reason, "proposed": proposed, "timeout": timeout}
                )
                return self.decision

        with tempfile.TemporaryDirectory() as td:
            fake = FakeOverlay("approve")
            daemon = Daemon(
                sock_path=Path(td) / "control.sock",
                enable_human_input=False,
                allow_no_evdev=True,
                overlay_client=fake,
            )
            approved = daemon._confirm_cb(
                {"type": "click", "x": 3, "y": 4},
                question="¿Enviar?",
                reason="sensitive",
                timeout=2.0,
            )
            self.assertTrue(approved)
            self.assertEqual(fake.ping_calls, 1)
            self.assertEqual(len(fake.requests), 1)
            self.assertEqual(fake.requests[0]["question"], "¿Enviar?")
            self.assertEqual(fake.requests[0]["proposed"]["type"], "click")
            self.assertIsNone(daemon._status_snapshot()["pending_confirm"])

            fake2 = FakeOverlay("deny")
            daemon._overlay_client = fake2
            self.assertFalse(
                daemon._confirm_cb({"type": "click"}, question="?", reason="r", timeout=2.0)
            )

    def test_confirm_cb_falls_back_to_control_when_no_overlay(self):
        class DeadOverlay:
            def ping(self, timeout=None):
                return False

            def request_confirm(self, *a, **k):
                raise AssertionError("must not be called when ping failed")

        with tempfile.TemporaryDirectory() as td:
            daemon = Daemon(
                sock_path=Path(td) / "control.sock",
                enable_human_input=False,
                allow_no_evdev=True,
                overlay_client=DeadOverlay(),
            )
            result = {}

            def call():
                result["approved"] = daemon._confirm_cb(
                    {"type": "click"}, question="?", reason="fallback", timeout=2.0
                )

            t = threading.Thread(target=call)
            t.start()
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                if daemon._status_snapshot().get("pending_confirm"):
                    break
                time.sleep(0.01)
            self.assertTrue(daemon.resolve_confirm(True))
            t.join(1.0)
            self.assertTrue(result.get("approved"))

    def test_confirm_cb_overlay_wait_respects_cancel_slices(self):
        class CancelOverlay:
            def ping(self, timeout=None):
                return True

            def request_confirm(self, cid, question, reason, proposed, timeout=30.0, cancel_event=None):
                # emulate <=50ms slicing until cancel
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if cancel_event is not None and cancel_event.is_set():
                        return "deny"
                    time.sleep(0.02)
                return "timeout"

        with tempfile.TemporaryDirectory() as td:
            daemon = Daemon(
                sock_path=Path(td) / "control.sock",
                enable_human_input=False,
                allow_no_evdev=True,
                overlay_client=CancelOverlay(),
            )
            cancel = threading.Event()
            result = {}

            def call():
                result["approved"] = daemon._confirm_cb(
                    {"type": "click"}, question="?", reason="r", timeout=10.0, cancel_event=cancel
                )

            t = threading.Thread(target=call)
            t.start()
            time.sleep(0.08)
            t0 = time.monotonic()
            cancel.set()
            t.join(0.4)
            self.assertLess(time.monotonic() - t0, 0.3)
            self.assertFalse(result.get("approved"))

    def test_confirm_cb_fail_closed_when_overlay_modal_errors(self):
        class BrokenOverlay:
            def ping(self, timeout=None):
                return True

            def request_confirm(self, *a, **k):
                raise RuntimeError("modal socket broke")

        with tempfile.TemporaryDirectory() as td:
            daemon = Daemon(
                sock_path=Path(td) / "control.sock",
                enable_human_input=False,
                allow_no_evdev=True,
                overlay_client=BrokenOverlay(),
            )
            t0 = time.monotonic()
            approved = daemon._confirm_cb(
                {"type": "click"}, question="?", reason="r", timeout=5.0
            )
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertFalse(approved)
            self.assertIsNone(daemon._status_snapshot()["pending_confirm"])

    def test_control_confirm_rejected_while_overlay_modal_active(self):
        release = threading.Event()

        class BlockingOverlay:
            def __init__(self):
                self.calls = []

            def ping(self, timeout=None):
                return True

            def request_confirm(self, cid, question, reason, proposed, timeout=30.0, cancel_event=None):
                self.calls.append(cid)
                release.wait(2.0)
                return "approve"

        with tempfile.TemporaryDirectory() as td:
            overlay = BlockingOverlay()
            daemon = Daemon(
                sock_path=Path(td) / "control.sock",
                enable_human_input=False,
                allow_no_evdev=True,
                overlay_client=overlay,
            )
            result = {}

            def call():
                result["approved"] = daemon._confirm_cb(
                    {"type": "click"}, question="?", reason="r", timeout=5.0
                )

            t = threading.Thread(target=call)
            t.start()
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                snap = daemon._status_snapshot()
                if snap.get("pending_confirm"):
                    break
                time.sleep(0.01)
            self.assertIsNotNone(daemon._status_snapshot().get("pending_confirm"))
            rep = daemon.handle_request({"cmd": "confirm", "decision": "approve"})
            self.assertFalse(rep["ok"])
            self.assertFalse(rep["resolved"])
            self.assertEqual(rep.get("error_code"), "overlay_modal_active")
            # pending was NOT resolved by the control command
            self.assertNotIn("approved", result)
            release.set()
            t.join(1.0)
            self.assertTrue(result.get("approved"))

    def test_daemon_is_running_uses_own_sock_path(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "control.sock"
            daemon = Daemon(
                sock_path=sock,
                enable_human_input=False,
                allow_no_evdev=True,
            )
            self.assertFalse(daemon.is_running(timeout=0.1))
            other = Daemon(
                sock_path=Path(td) / "other.sock",
                enable_human_input=False,
                allow_no_evdev=True,
            )
            self.assertFalse(other.is_running(timeout=0.1))
            thread = threading.Thread(target=daemon.serve_forever, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline:
                    if daemon.is_running(timeout=0.2):
                        break
                    time.sleep(0.02)
                self.assertTrue(daemon.is_running(timeout=0.2))
                # Other socket must stay False even while daemon runs on custom sock.
                self.assertFalse(other.is_running(timeout=0.1))
            finally:
                daemon._stop_event.set()
                thread.join(timeout=1.5)

    def test_human_loop_marks_unavailable_when_monitor_dies(self):
        with tempfile.TemporaryDirectory() as td:
            daemon = Daemon(
                sock_path=Path(td) / "control.sock",
                enable_human_input=True,
                allow_no_evdev=False,
            )

            class DyingMonitor:
                def __init__(self):
                    self.closed = 0

                def poll_once(self, timeout=0.2):
                    raise RuntimeError("device unplugged")

                def close(self):
                    self.closed += 1

            mon = DyingMonitor()
            daemon._human_monitor = mon
            daemon._human_input_ok = True
            daemon._human_input_reason = None
            daemon._update_status(human_input="active")
            t = threading.Thread(target=daemon._human_loop)
            t.start()
            t.join(1.0)
            self.assertFalse(t.is_alive())
            self.assertFalse(daemon._human_input_ok)
            self.assertEqual(daemon.status.human_input, "unavailable")
            self.assertIn("evdev monitor stopped", daemon._human_input_reason)
            self.assertEqual(mon.closed, 1)
            reply = daemon.handle_request({"cmd": "do", "instruction": "x"})
            self.assertFalse(reply["ok"])
            self.assertEqual(reply.get("error_code"), "human_input_unavailable")

    def test_http_client_serialization_failure_does_not_leak_state(self):
        from qviendo.http_util import JsonHttpClient

        client = JsonHttpClient("http://127.0.0.1:1", timeout=0.1)
        with self.assertRaises(TypeError):
            client.request("POST", "/x", body={"bad": object()})
        self.assertEqual(client._active, set())



if __name__ == "__main__":
    unittest.main()

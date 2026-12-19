import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from qviendo import daemon as daemon_mod
from qviendo.daemon import Daemon


class FakeProc:
    def __init__(self):
        self.terminated = False
        self.killed = False
        self.wait_calls = 0
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def wait(self, timeout=None):
        self.wait_calls += 1
        return 0

    def kill(self):
        self.killed = True
        self.returncode = -9


class TestOverlayAutostart(unittest.TestCase):
    def _daemon(self, **kwargs):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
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
        self.addCleanup(env_patch.stop)
        return Daemon(
            sock_path=Path(td.name) / "control.sock",
            enable_human_input=False,
            allow_no_evdev=True,
            repo_root=Path(__file__).resolve().parents[1],
            overlay_autostart=True,
            overlay_start_timeout=0.5,
            **kwargs,
        )

    def test_ensure_overlay_spawns_once_when_stopped_and_stops_cleanly(self):
        daemon = self._daemon()
        state = {"running": False}
        popens = []
        fake_proc = FakeProc()

        class FakeClient:
            def __init__(self, *a, **k):
                pass

            def ping(self, timeout=None):
                return state["running"]

        def fake_popen(cmd, **kwargs):
            popens.append((cmd, kwargs))
            state["running"] = True
            return fake_proc

        with mock.patch.object(daemon_mod, "OverlayClient", FakeClient):
            with mock.patch.object(daemon_mod.subprocess, "Popen", side_effect=fake_popen):
                with mock.patch.object(daemon_mod, "_overlay_state", return_value="stopped"):
                    self.assertTrue(daemon._ensure_overlay())
                    self.assertEqual(len(popens), 1)
                    cmd, kwargs = popens[0]
                    self.assertEqual(cmd[1:], ["-m", "qviendo", "overlay"])
                    self.assertTrue(kwargs.get("start_new_session"))
                    self.assertIs(kwargs.get("stdin"), daemon_mod.subprocess.DEVNULL)
                    self.assertIs(kwargs.get("stdout"), daemon_mod.subprocess.DEVNULL)
                    self.assertIs(kwargs.get("stderr"), daemon_mod.subprocess.DEVNULL)
                    self.assertIn("src", kwargs["env"]["PYTHONPATH"])
                    # second ensure while running: no duplicate process
                    self.assertTrue(daemon._ensure_overlay())
                    self.assertEqual(len(popens), 1)
                    self.assertEqual(daemon.status.overlay, "running")
                daemon._stop_overlay_process()
        self.assertTrue(fake_proc.terminated)
        self.assertGreaterEqual(fake_proc.wait_calls, 1)
        self.assertIsNone(daemon._overlay_proc)

    def test_ensure_overlay_does_not_spawn_if_already_running(self):
        daemon = self._daemon()
        popens = []

        class FakeClient:
            def __init__(self, *a, **k):
                pass

            def ping(self, timeout=None):
                return True

        with mock.patch.object(daemon_mod, "OverlayClient", FakeClient):
            with mock.patch.object(daemon_mod.subprocess, "Popen", side_effect=lambda *a, **k: popens.append(1)):
                self.assertTrue(daemon._ensure_overlay())
        self.assertEqual(popens, [])
        self.assertEqual(daemon.status.overlay, "running")

    def test_hotkey_text_toggle_ensures_overlay_and_shows_hides_panel(self):
        daemon = self._daemon()
        calls = []

        class FakeOverlay:
            def ping(self, timeout=None):
                return True

            def show_panel(self, timeout=None):
                calls.append("show")
                return True

            def hide_panel(self, timeout=None):
                calls.append("hide")
                return True

            def state(self, timeout=None, **kw):
                calls.append("state")
                return True

        daemon._overlay_client = FakeOverlay()
        with mock.patch.object(daemon, "_ensure_overlay", wraps=daemon._ensure_overlay) as ensure:
            r1 = daemon.handle_request({"cmd": "hotkey", "arg": "toggle"})
            self.assertTrue(r1["ok"])
            self.assertEqual(r1.get("panel"), "shown")
            r2 = daemon.handle_request({"cmd": "hotkey", "arg": "toggle"})
            self.assertEqual(r2.get("panel"), "hidden")
        self.assertGreaterEqual(ensure.call_count, 2)
        self.assertEqual(calls, ["show", "hide"])


if __name__ == "__main__":
    unittest.main()

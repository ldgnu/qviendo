import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from qviendo import cli
from qviendo.local_actions import LocalActionError, open_target, resolve_open_target


class TestCliLocal(unittest.TestCase):
    def _run_cli(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(argv)
        return rc, json.loads(buf.getvalue())

    def test_label_without_overlay_returns_clear_error(self):
        with mock.patch.dict(os.environ, {"QVIENDO_OVERLAY_SOCK": "/nonexistent/overlay.sock"}):
            rc, out = self._run_cli(["label", "hola", "mundo"])
        self.assertEqual(rc, 1)
        self.assertFalse(out["ok"])
        self.assertIn("overlay", out["error"].lower())

    def test_label_sends_text_annotation_to_overlay(self):
        calls = {}

        class FakeClient:
            def __init__(self, *a, **k):
                pass

            def ping(self, timeout=None):
                return True

            def annotate(self, ann, **kwargs):
                calls["ann"] = ann
                calls["kwargs"] = kwargs
                return True

        with mock.patch("qviendo.overlay.OverlayClient", FakeClient):
            rc, out = self._run_cli(["label", "recordatorio", "--ttl-ms", "2500"])
        self.assertEqual(rc, 0)
        self.assertTrue(out["ok"])
        self.assertEqual(calls["ann"]["shape"], "text")
        self.assertEqual(calls["ann"]["label"], "recordatorio")
        self.assertEqual(calls["ann"]["ttl_ms"], 2500)
        self.assertIsNone(calls["kwargs"].get("frame_width"))
        self.assertIsNone(calls["kwargs"].get("frame_height"))

    def test_open_uses_xdg_open_argv_without_shell_and_validates(self):
        proc = mock.Mock(returncode=0)
        with mock.patch("qviendo.local_actions.subprocess.run", return_value=proc) as run:
            rc, out = self._run_cli(["open", "https://example.com/a b"])
        self.assertEqual(rc, 0)
        self.assertTrue(out["ok"])
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["xdg-open", "https://example.com/a b"])
        self.assertFalse(kwargs.get("shell", False))

        for bad in ("", "   ", "-rf", "a\x00b", "a\x01b", "a\x7fb", "missing/relative/path"):
            with self.assertRaises(LocalActionError, msg=bad):
                resolve_open_target(bad)
        for bad_url in (
            "file:///etc/passwd", "ssh://host/x", "smb://host/share",
            "javascript:alert(1)", "data:text/html,hi", "ftp://host/x",
            "tel:+123456", "http://", "https:///nohost", "mailto:",
        ):
            with self.assertRaises(LocalActionError, msg=bad_url):
                resolve_open_target(bad_url)
        self.assertEqual(resolve_open_target("http://example.com"), "http://example.com")
        self.assertEqual(resolve_open_target("mailto:a@example.com"), "mailto:a@example.com")
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(resolve_open_target(td), td)

    def test_open_aliases_files_and_downloads(self):
        self.assertEqual(resolve_open_target("files"), str(Path.home()))
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "Descargas").mkdir()
            with mock.patch.object(Path, "home", return_value=home):
                self.assertEqual(resolve_open_target("downloads"), str(home / "Descargas"))
        with mock.patch("qviendo.local_actions.subprocess.run", side_effect=FileNotFoundError()):
            res = open_target("https://example.com")
        self.assertFalse(res["ok"])
        self.assertIn("xdg-open", res["error"])

    def test_label_validates_coords_text_and_overlay_rejection(self):
        called = []

        class RejectClient:
            def __init__(self, *a, **k):
                pass

            def ping(self, timeout=None):
                return True

            def annotate(self, ann, **kwargs):
                called.append(ann)
                return False

        with mock.patch("qviendo.overlay.OverlayClient", RejectClient):
            for argv in (
                ["label", "x", "--x", "nan"],
                ["label", "x", "--y", "inf"],
                ["label", "x", "--x", "100001"],
                ["label", "x" * 501],
            ):
                rc, out = self._run_cli(argv)
                self.assertEqual(rc, 2, argv)
                self.assertFalse(out["ok"])
            self.assertEqual(called, [])
            rc, out = self._run_cli(["label", "hola", "--x", "10", "--y", "20"])
            self.assertEqual(rc, 1)
            self.assertFalse(out["ok"])
            self.assertIn("rechazó", out["error"])

    def test_consent_without_accept_does_not_write(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "cfg"
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}):
                rc, out = self._run_cli(["consent"])
                path = cfg / "qviendo" / "consent.json"
                self.assertEqual(rc, 0)
                self.assertTrue(out["ok"])
                self.assertFalse(out["written"])
                self.assertEqual(out["requires_flag"], "--accept")
                self.assertFalse(path.exists())
                self.assertFalse((cfg / "qviendo").exists())

    def test_consent_command_writes_file_without_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "cfg"
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}):
                rc, out = self._run_cli(["consent", "--accept"])
                path = cfg / "qviendo" / "consent.json"
                self.assertEqual(rc, 0)
                self.assertTrue(out["ok"])
                self.assertTrue(path.is_file())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                data = json.loads(path.read_text())
                self.assertTrue(data["accepted"])
                self.assertTrue(data["explicit_flag"])
                self.assertNotIn("SECRET", path.read_text())


if __name__ == "__main__":
    unittest.main()

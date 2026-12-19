import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qviendo import userconfig


class TestUserConfig(unittest.TestCase):
    def test_app_notes_exact_wildcard_safe_and_bounded(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td)
            (cfg / "qviendo").mkdir()
            (cfg / "qviendo" / "apps.json").write_text(
                json.dumps(
                    {
                        "firefox": "nota exacta",
                        "firefox*": "nota prefijo",
                        "kitty*": "nota kitty",
                        "bad": 123,
                        "": "ignored",
                        "empty": "",
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}):
                self.assertEqual(userconfig.note_for_app("firefox"), "nota exacta")
                self.assertEqual(userconfig.note_for_app("firefox-esr"), "nota prefijo")
                self.assertEqual(userconfig.note_for_app("kitty"), "nota kitty")
                self.assertIsNone(userconfig.note_for_app("bad"))
                self.assertIsNone(userconfig.note_for_app("empt"))
                self.assertIsNone(userconfig.note_for_app("other"))
                self.assertIsNone(userconfig.note_for_app(None))
                notes = userconfig.load_app_notes()
                self.assertNotIn("bad", notes)
                self.assertNotIn("empty", notes)

    def test_app_notes_invalid_json_and_oversize_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td)
            (cfg / "qviendo").mkdir()
            path = cfg / "qviendo" / "apps.json"
            path.write_text("{not json", encoding="utf-8")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}):
                self.assertEqual(userconfig.load_app_notes(), {})
            path.write_text(json.dumps({"app": "x" * (userconfig.MAX_APPS_JSON_BYTES + 10)}), encoding="utf-8")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}):
                self.assertEqual(userconfig.load_app_notes(), {})

    def test_consent_write_and_read_with_mode_0600(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td)
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}):
                self.assertFalse(userconfig.consent_accepted())
                info = userconfig.write_consent("deepseek-v4.1-flash", "opencode-go", explicit_flag=True)
                path = Path(info["path"])
                self.assertTrue(path.is_file())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertTrue(userconfig.consent_accepted())
                data = json.loads(path.read_text())
                self.assertTrue(data["accepted"])
                self.assertTrue(data["explicit_flag"])
                self.assertEqual(data["provider"], "opencode-go")
                self.assertNotIn("token", json.dumps(data).lower())


if __name__ == "__main__":
    unittest.main()

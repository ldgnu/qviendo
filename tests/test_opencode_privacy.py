import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from subprocess import CompletedProcess

from qviendo import opencode_server as srv


class _FakeRunner:
    def __init__(self, export_payload, secret_sentinel="SECRET_SENTINEL_XYZ"):
        self.export_payload = export_payload
        self.secret_sentinel = secret_sentinel
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append((list(args), kwargs))
        if "export" in args:
            return CompletedProcess(args, 0, stdout=json.dumps(self.export_payload).encode(), stderr=b"")
        if "import" in args:
            return CompletedProcess(args, 0, stdout=b"", stderr=b"Imported 1 credential")
        if "logout" in args:
            return CompletedProcess(args, 0, stdout=b"", stderr=b"")
        return CompletedProcess(args, 0, stdout=b"", stderr=b"")


class TestOpenCodePrivacy(unittest.TestCase):
    def test_private_data_dir_mode_0700_and_env(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private-data"
            info = srv.prepare_private_data_dir(root)
            self.assertTrue((root / "opencode").is_dir())
            self.assertEqual((root.stat().st_mode & 0o777), 0o700)
            self.assertEqual(((root / "opencode").stat().st_mode & 0o777), 0o700)
            self.assertEqual(info["data_dir"], str(root / "opencode"))
            env, einfo = srv.build_dedicated_env(
                "pw-not-logged",
                Path(__file__).resolve().parents[1],
                base_env={"PATH": os.environ.get("PATH", ""), "XDG_DATA_HOME": "/tmp/should-not-win"},
                data_home=root,
            )
            self.assertEqual(env["XDG_DATA_HOME"], str(root))
            self.assertEqual(env["OPENCODE_CONFIG_DIR"], str(Path(__file__).resolve().parents[1] / "contrib" / "opencode"))
            self.assertEqual(einfo["mode"], "private")
            self.assertNotIn("OPENCODE_DB", env)

    def test_sync_credentials_filters_and_never_prints_secret(self):
        sentinel = "SECRET_SENTINEL_TOKEN_ABC"
        export = [
            {
                "id": "cred_1",
                "integrationID": "opencode",
                "label": "Javier",
                "value": {"type": "oauth", "refresh": sentinel, "access": sentinel + "_2"},
            },
            {
                "id": "cred_2",
                "integrationID": "mcp_cloudflare",
                "label": "cloudflare",
                "value": {"type": "oauth", "refresh": "OTHER_SECRET"},
            },
            {
                "id": "cred_3",
                "integrationID": "opencode-go",
                "label": "go",
                "value": {"type": "api", "key": "GO_SECRET"},
            },
        ]
        runner = _FakeRunner(export, sentinel)
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private-data"
            home = Path(td) / "share" / "opencode"
            home.mkdir(parents=True)
            with redirect_stdout(out), redirect_stderr(err):
                res = srv.sync_credentials(
                    data_home=root,
                    home_data_dir=home,
                    runner=runner,
                    env_source={"PATH": os.environ.get("PATH", "")},
                )
        printed = out.getvalue() + err.getvalue() + json.dumps(res)
        self.assertNotIn(sentinel, printed)
        self.assertNotIn("OTHER_SECRET", printed)
        self.assertNotIn("GO_SECRET", printed)
        self.assertTrue(res.get("synced"))
        self.assertEqual(res.get("exported"), 3)
        self.assertEqual(res.get("imported"), 1)
        import_calls = [c for c in runner.calls if "import" in c[0]]
        self.assertEqual(len(import_calls), 1)
        import_kwargs = import_calls[0][1]
        imported_payload = json.loads(import_kwargs["input"].decode())
        self.assertEqual([item["integrationID"] for item in imported_payload], ["opencode", "opencode-go"])
        self.assertTrue(all(item["integrationID"] != "mcp_cloudflare" for item in imported_payload))
        self.assertEqual(import_kwargs["env"]["XDG_DATA_HOME"], str(root))
        export_calls = [c for c in runner.calls if "export" in c[0]]
        self.assertIn("--standalone", export_calls[0][0])
        self.assertIn("--standalone", import_calls[0][0])

    def test_sync_credentials_skips_when_present(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private-data"
            data = root / "opencode"
            data.mkdir(parents=True)
            con = sqlite3.connect(str(data / "opencode.db"))
            con.execute(
                "create table credential (id text, integration_id text, label text, value text, "
                "connector_id text, method_id text, active int, time_created int, time_updated int)"
            )
            con.execute(
                "insert into credential values ('c1','opencode','Javier','x',null,null,1,1,1)"
            )
            con.commit()
            con.close()
            runner = _FakeRunner([])
            empty_home = Path(td) / "empty-home" / "opencode"
            res = srv.sync_credentials(
                data_home=root,
                home_data_dir=empty_home,
                runner=runner,
            )
            self.assertTrue(res.get("skipped"))
            self.assertEqual(runner.calls, [])

    def _write_cred_db(self, data_dir: Path, rows: list[tuple], value: str = "SECRET_DB_VALUE") -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(data_dir / "opencode.db"))
        con.execute(
            "create table credential (id text, integration_id text, label text, value text, "
            "connector_id text, method_id text, active int, time_created int, time_updated int)"
        )
        for id_, integration, active, tc, tu in rows:
            con.execute(
                "insert into credential values (?,?,?,?,null,null,?,?,?)",
                (id_, integration, "Javier", value, active, tc, tu),
            )
        con.commit()
        con.close()

    def test_sync_credentials_resyncs_when_private_metadata_is_stale(self):
        sentinel = "SECRET_SENTINEL_TOKEN_STALE"
        export = [
            {
                "id": "cred_new",
                "integrationID": "opencode",
                "label": "Javier",
                "value": {"type": "oauth", "refresh": sentinel, "access": sentinel + "_2"},
            }
        ]
        runner = _FakeRunner(export, sentinel)
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private-data"
            home = Path(td) / "share" / "opencode"
            self._write_cred_db(root / "opencode", [("cred_old", "opencode", 1, 10, 10)])
            self._write_cred_db(home, [("cred_new", "opencode", 1, 20, 20)])
            stale, reason = srv.credentials_stale(root / "opencode", home)
            self.assertTrue(stale)
            self.assertIn("opencode", reason or "")
            with redirect_stdout(out), redirect_stderr(err):
                res = srv.sync_credentials(
                    data_home=root,
                    home_data_dir=home,
                    runner=runner,
                    env_source={"PATH": os.environ.get("PATH", "")},
                )
        printed = out.getvalue() + err.getvalue() + json.dumps(res)
        self.assertNotIn(sentinel, printed)
        self.assertNotIn("SECRET_DB_VALUE", printed)
        self.assertTrue(res.get("synced"))
        self.assertTrue(res.get("resynced"))
        self.assertTrue(any("logout" in c[0] for c in runner.calls))
        import_calls = [c for c in runner.calls if "import" in c[0]]
        self.assertEqual(len(import_calls), 1)
        self.assertEqual(import_calls[0][1]["env"]["XDG_DATA_HOME"], str(root))
        export_calls = [c for c in runner.calls if "export" in c[0]]
        self.assertEqual(export_calls[0][1]["env"]["XDG_DATA_HOME"], str(home.parent))

    def test_sync_credentials_skips_when_metadata_up_to_date(self):
        runner = _FakeRunner([])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private-data"
            home = Path(td) / "share" / "opencode"
            self._write_cred_db(root / "opencode", [("cred_same", "opencode", 1, 20, 30)])
            self._write_cred_db(home, [("cred_same", "opencode", 1, 20, 30)])
            res = srv.sync_credentials(
                data_home=root,
                home_data_dir=home,
                runner=runner,
                env_source={"PATH": os.environ.get("PATH", "")},
            )
            self.assertTrue(res.get("skipped"))
            self.assertFalse(res.get("synced"))
            self.assertEqual(runner.calls, [])

    def test_sync_credentials_aborts_without_touching_private_if_export_fails(self):
        class FailExportRunner(_FakeRunner):
            def __call__(self, args, **kwargs):
                self.calls.append((list(args), kwargs))
                if "export" in args:
                    return CompletedProcess(args, 1, stdout=b"", stderr=b"boom")
                return CompletedProcess(args, 0, stdout=b"", stderr=b"")

        runner = FailExportRunner([])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private-data"
            home = Path(td) / "share" / "opencode"
            self._write_cred_db(root / "opencode", [("cred_old", "opencode", 1, 10, 10)])
            self._write_cred_db(home, [("cred_new", "opencode", 1, 20, 20)])
            res = srv.sync_credentials(
                data_home=root,
                home_data_dir=home,
                runner=runner,
                env_source={"PATH": os.environ.get("PATH", "")},
            )
            self.assertFalse(res.get("synced"))
            self.assertIn("export", res.get("error", ""))
            self.assertFalse(any("import" in c[0] or "logout" in c[0] for c in runner.calls))
            meta = srv._credential_metadata(root / "opencode")
        self.assertEqual([m["id"] for m in meta], ["cred_old"])

    def test_cleanup_private_database_purges_marker_db_and_wal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private-data"
            data = root / "opencode"
            data.mkdir(parents=True)
            db = data / "opencode.db"
            backup_dir = Path(td) / "backups"
            marker = b"QVIENDO_SYNTHETIC_MARKER_1234567890"
            con = sqlite3.connect(str(db))
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA wal_autocheckpoint=0")
            con.execute("create table blob (id integer primary key, data blob)")
            con.execute("insert into blob(data) values (?)", (marker,))
            con.commit()
            con.execute("delete from blob")
            con.execute("insert into blob(data) values (?)", (b"x" * 4000,))
            con.commit()
            # Keep connection open so WAL exists while cleanup runs (same as live server).
            before_hits = {}
            for name in ("opencode.db", "opencode.db-wal", "opencode.db-shm"):
                p = data / name
                before_hits[name] = p.read_bytes().count(marker) if p.exists() else 0
            self.assertGreater(sum(before_hits.values()), 0, before_hits)
            res = srv.cleanup_private_database(data, backup_dir=backup_dir)
            self.assertIsNone(res.get("error"), res)
            after_hits = {}
            for name in ("opencode.db", "opencode.db-wal", "opencode.db-shm"):
                p = data / name
                after_hits[name] = p.read_bytes().count(marker) if p.exists() else 0
            con.close()
            self.assertEqual(sum(after_hits.values()), 0, after_hits)
            self.assertTrue(res.get("vacuumed"))
            self.assertTrue(res.get("backup_removed"))
            self.assertEqual(list(backup_dir.glob("*.db")), [])

    def test_filter_opencode_env_strips_secrets_and_dedicated_env_never_forwards(self):
        raw = {
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "HOME": "/home/test",
            "WAYLAND_DISPLAY": "wayland-1",
            "FREELLMAPI_API_KEY": "FREELLMAPI_SECRET_SHOULD_NOT_LEAK",
            "GROQ_API_KEY": "GROQ_SECRET_SHOULD_NOT_LEAK",
            "OPENCODE_PASSWORD": "user-provided-secret",
            "OPENAI_API_KEY": "sk-should-not-leak",
            "QVIENDO_CONTROL_SOCK": "/tmp/whatever.sock",
        }
        filtered = srv.filter_opencode_env(raw)
        for secret_key in ("FREELLMAPI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY", "OPENCODE_PASSWORD", "QVIENDO_CONTROL_SOCK"):
            self.assertNotIn(secret_key, filtered)
        self.assertEqual(filtered["WAYLAND_DISPLAY"], "wayland-1")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "private-data"
            env, _info = srv.build_dedicated_env(
                "ephemeral-password",
                Path(__file__).resolve().parents[1],
                base_env=raw,
                data_home=root,
            )
            dumped = json.dumps(env)
            self.assertNotIn("FREELLMAPI_SECRET_SHOULD_NOT_LEAK", dumped)
            self.assertNotIn("GROQ_SECRET_SHOULD_NOT_LEAK", dumped)
            self.assertNotIn("sk-should-not-leak", dumped)
            self.assertEqual(env["OPENCODE_PASSWORD"], "ephemeral-password")

    def test_cleanup_missing_db_is_noop(self):
        with tempfile.TemporaryDirectory() as td:
            res = srv.cleanup_private_database(Path(td) / "opencode")
            self.assertFalse(res["db_exists"])
            self.assertIsNone(res["error"])


if __name__ == "__main__":
    unittest.main()

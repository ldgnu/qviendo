"""Dedicated OpenCode server helper (v1a).

Privacy solution (validated in docs/opencode-privacy.md):

* Data dir dedicated to qviendo: ``~/.local/share/qviendo/opencode-data``
  (via ``XDG_DATA_HOME``), mode 0700.
* The valid ``opencode`` OAuth credential lives in OpenCode's credential table
  (not in the stale ``auth.json``). It is copied silently using
  ``opencode auth export --standalone`` piped into
  ``opencode auth import --standalone`` with ``XDG_DATA_HOME`` pointed at the
  private dir. Secret values are never logged, printed or written to the repo.
* After every turn/session the brain deletes the OpenCode session via API and
  this module runs ``PRAGMA wal_checkpoint(TRUNCATE)`` + ``VACUUM`` (with a
  tmpfs backup that is unlinked immediately) on the *private* DB so synthetic
  frame markers do not remain in DB/WAL. The normal home DB is never touched.

The legacy tmpfs mode (``/dev/shm/qviendo-opencode``) is kept only for explicit
probes: a fresh tmpfs DB without imported credentials fails with 401.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import signal
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .http_util import JsonHttpClient, RequestCancelled

DEFAULT_TMPFS_HOME = "/dev/shm/qviendo-opencode"
DEFAULT_HOME_DATA = Path.home() / ".local" / "share" / "opencode"
DEFAULT_PRIVATE_HOME = Path.home() / ".local" / "share" / "qviendo" / "opencode-data"
OPENCODE_BINARY = os.environ.get("QVIENDO_OPENCODE_BIN", "opencode")
_DEFAULT_AGENT = "qviendo"
# Minimal allowlist: never forward FREELLMAPI_API_KEY/GROQ/other tokens to opencode.
OPENCODE_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TMPDIR",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "XDG_CONFIG_DIRS",
    "XDG_DATA_DIRS",
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
    "DBUS_SESSION_BUS_ADDRESS",
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "SWAYSOCK",
)


def filter_opencode_env(source: dict[str, str] | None) -> dict[str, str]:
    src = os.environ if source is None else source
    return {k: src[k] for k in OPENCODE_ENV_ALLOWLIST if k in src}


def private_data_home() -> Path:
    override = os.environ.get("QVIENDO_OPENCODE_DATA_HOME")
    return Path(override) if override else DEFAULT_PRIVATE_HOME


def _data_dir_for(data_home: str | Path) -> Path:
    return Path(data_home) / "opencode"


def prepare_private_data_dir(data_home: str | Path | None = None) -> dict:
    """Create the private XDG_DATA_HOME root and its ``opencode`` dir (0700)."""
    root = Path(data_home) if data_home else private_data_home()
    data = _data_dir_for(root)
    data.mkdir(parents=True, exist_ok=True)
    for p in (root, data):
        try:
            p.chmod(0o700)
        except OSError:
            pass
    return {
        "mode": "private",
        "data_home": str(root),
        "data_dir": str(data),
        "db_path": str(data / "opencode.db"),
        "index": _dir_mode(root),
    }


def _dir_mode(path: Path) -> str | None:
    try:
        return oct(path.stat().st_mode & 0o777)
    except OSError:
        return None


def prepare_tmpfs_data_dir(
    tmpfs_home: str | Path = DEFAULT_TMPFS_HOME,
    home_data_dir: str | Path = DEFAULT_HOME_DATA,
    auth_source: str | Path | None = None,
) -> dict:
    """Legacy tmpfs probe (does not carry refreshed credentials; may 401)."""
    base_home = Path(tmpfs_home)
    data = base_home / "opencode"
    data.mkdir(parents=True, exist_ok=True)
    try:
        base_home.chmod(0o700)
        data.chmod(0o700)
    except OSError:
        pass
    src = Path(auth_source) if auth_source else Path(home_data_dir) / "auth.json"
    link = data / "auth.json"
    auth_linked = False
    if src.exists():
        if not link.exists() and not link.is_symlink():
            os.symlink(src, link)
        auth_linked = link.is_symlink() and Path(os.path.realpath(link)) == Path(os.path.realpath(src))
    return {
        "mode": "tmpfs",
        "tmpfs_home": str(base_home),
        "data_dir": str(data),
        "db_path": str(data / "opencode.db"),
        "auth_json_symlinked": auth_linked,
        "auth_source_exists": src.exists(),
    }


_OPENCODE_INTEGRATIONS = ("opencode", "opencode-go")


def _credential_metadata(data_dir: str | Path | None = None) -> list[dict]:
    """Read ONLY credential metadata (never the secret ``value`` column).

    Used to detect that the private data dir holds an older/stale credential
    than the main OpenCode data dir after a refresh/rotation.
    """
    db = Path(data_dir or _data_dir_for(private_data_home())) / "opencode.db"
    if not db.is_file():
        return []
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute(
                "select integration_id, id, active, time_created, time_updated from credential"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    out: list[dict] = []
    for row in rows:
        integration = str(row[0] or "").lower()
        if integration not in _OPENCODE_INTEGRATIONS:
            continue
        out.append(
            {
                "integration_id": integration,
                "id": str(row[1] or ""),
                "active": 1 if int(row[2] or 0) == 1 else 0,
                "time_created": row[3],
                "time_updated": row[4],
            }
        )
    return out


def _active_credential_signatures(rows: list[dict]) -> dict[str, str]:
    """Return active credential identity (integration -> credential id).

    Only metadata is compared; timestamps are intentionally not compared
    because ``auth import`` assigns fresh timestamps to the imported copy.
    """
    sigs: dict[str, str] = {}
    for row in rows:
        if row.get("active") == 1:
            sigs[row["integration_id"]] = str(row.get("id") or "")
    return sigs


def credentials_stale(
    private_data_dir: str | Path,
    home_data_dir: str | Path = DEFAULT_HOME_DATA,
) -> tuple[bool, str | None]:
    """Compare active credential metadata: private data dir vs main data dir.

    Returns ``(False, None)`` when main metadata is unavailable/empty (never
    forces an import blindly) or when active signatures match. Never reads or
    returns secret values.
    """
    main_rows = _credential_metadata(home_data_dir)
    main_active = _active_credential_signatures(main_rows)
    if not main_active:
        return False, None
    private_active = _active_credential_signatures(_credential_metadata(private_data_dir))
    if not private_active:
        return True, "private data dir has no active credential"
    for integration, sig in main_active.items():
        if private_active.get(integration) != sig:
            return True, f"{integration} credential metadata differs from main"
    return False, None


def _own_credential_count(data_dir: str | Path | None = None) -> int:
    db = Path(data_dir or _data_dir_for(private_data_home())) / "opencode.db"
    if not db.is_file():
        return 0
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute(
                "select count(*) from credential where lower(integration_id) in ('opencode','opencode-go') and active = 1"
            ).fetchone()
            return int(rows[0] or 0)
        finally:
            con.close()
    except sqlite3.Error:
        return 0


def _default_env() -> dict[str, str]:
    return dict(os.environ)


def sync_credentials(
    data_home: str | Path | None = None,
    home_data_dir: str | Path = DEFAULT_HOME_DATA,
    *,
    force: bool = False,
    runner=subprocess.run,
    env_source: dict[str, str] | None = None,
) -> dict:
    """Silently import opencode OAuth credentials into the private data dir.

    Never prints, logs or returns credential contents. Returns counts/status
    metadata only. ``opencode auth export`` runs with ``--standalone`` against
    the home data dir (read-only) and the filtered JSON goes through stdin to
    ``opencode auth import --standalone`` with ``XDG_DATA_HOME`` set to the
    private dir.
    """
    root = Path(data_home) if data_home else private_data_home()
    info = prepare_private_data_dir(root)
    data_dir = Path(info["data_dir"])
    binary = OPENCODE_BINARY

    stale = False
    stale_reason: str | None = None
    if not force and _own_credential_count(data_dir) > 0:
        stale, stale_reason = credentials_stale(data_dir, home_data_dir)
        if not stale:
            return {
                "synced": False,
                "skipped": True,
                "reason": "credentials up to date",
                "imported": 0,
                "exported": 0,
            }
    export_data_dir = Path(home_data_dir)

    base_env = filter_opencode_env(env_source if env_source is not None else _default_env())
    home_env = dict(base_env)
    home_env["XDG_DATA_HOME"] = str(export_data_dir.parent)
    sys_env = dict(base_env)
    sys_env["XDG_DATA_HOME"] = str(root)

    try:
        exp = runner(
            [binary, "auth", "export", "--standalone"],
            env=home_env,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return {"synced": False, "error": f"auth export failed: {type(exc).__name__}", "imported": 0, "exported": 0}
    if getattr(exp, "returncode", 1) != 0:
        return {"synced": False, "error": "auth export rc != 0", "imported": 0, "exported": 0}
    try:
        arr = json.loads((exp.stdout or b"").decode("utf-8", "replace"))
    except Exception:
        return {"synced": False, "error": "auth export invalid json", "imported": 0, "exported": 0}
    if not isinstance(arr, list):
        return {"synced": False, "error": "auth export unexpected shape", "imported": 0, "exported": 0}
    selected = [
        item
        for item in arr
        if isinstance(item, dict)
        and str(item.get("integrationID", "")).lower() in ("opencode", "opencode-go")
    ]
    if not selected:
        return {"synced": False, "error": "no opencode credential found", "imported": 0, "exported": len(arr)}

    if force or stale:
        # Logout the existing private credentials so import actually overwrites them.
        # Only the private data dir env is used; main DB stays untouched.
        for item in selected:
            args = [binary, "auth", "logout", "--standalone", str(item.get("integrationID", "opencode"))]
            label = item.get("label")
            if isinstance(label, str) and label:
                args.append(label)
            try:
                runner(args, env=sys_env, capture_output=True, timeout=20, check=False)
            except Exception:
                pass

    try:
        imp = runner(
            [binary, "auth", "import", "--standalone"],
            env=sys_env,
            input=json.dumps(selected).encode("utf-8"),
            capture_output=True,
            timeout=30,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001
        return {"synced": False, "error": f"auth import failed: {type(exc).__name__}", "imported": 0, "exported": len(arr)}
    if getattr(imp, "returncode", 1) != 0:
        return {"synced": False, "error": "auth import rc != 0", "imported": 0, "exported": len(arr)}
    combined = ((getattr(imp, "stderr", b"") or b"") + b" " + (getattr(imp, "stdout", b"") or b"")).decode("utf-8", "replace")
    imported = 0
    for tok in combined.replace(",", " ").split():
        if tok.isdigit():
            # parse "<n> credentials" / "Imported <n>" conservatively below
            pass
    if "Imported" in combined:
        try:
            after = combined.split("Imported", 1)[1].strip().split()
            imported = int(after[0])
        except Exception:
            imported = 0
    return {
        "synced": True,
        "skipped": False,
        "resynced": bool(stale),
        "reason": stale_reason,
        "imported": imported,
        "exported": len(arr),
        "credentials_present": _own_credential_count(data_dir),
        "private_credential_metadata": _active_credential_signatures(_credential_metadata(data_dir)),
        "data_dir_mode": _dir_mode(root),
    }


def build_dedicated_env(
    password: str,
    repo_root: str | Path,
    tmpfs_home: str | Path = DEFAULT_TMPFS_HOME,
    base_env: dict[str, str] | None = None,
    use_tmpfs: bool = False,
    use_private: bool = True,
    data_home: str | Path | None = None,
) -> tuple[dict[str, str], dict]:
    """Build env for the dedicated loopback OpenCode server.

    Default is the private data dir (v1a). ``use_tmpfs=True`` is the legacy
    explicit probe; ``use_private=False`` uses the shared home data dir.
    """
    repo = Path(repo_root)
    env = filter_opencode_env(base_env if base_env is not None else os.environ)
    config_dir = repo / "contrib" / "opencode"
    env.update(
        {
            "OPENCODE_PASSWORD": password,
            "OPENCODE_CONFIG": str(config_dir / "qviendo.json"),
            "OPENCODE_CONFIG_DIR": str(config_dir),
        }
    )
    env.pop("OPENCODE_DB", None)
    if use_tmpfs:
        info = prepare_tmpfs_data_dir(tmpfs_home)
        env["XDG_DATA_HOME"] = info["tmpfs_home"]
    elif use_private:
        root = Path(data_home) if data_home else private_data_home()
        info = prepare_private_data_dir(root)
        env["XDG_DATA_HOME"] = str(root)
    else:
        env["XDG_DATA_HOME"] = str(Path(DEFAULT_HOME_DATA).parent)
        info = {
            "mode": "home",
            "tmpfs_home": None,
            "data_dir": str(DEFAULT_HOME_DATA),
            "db_path": str(DEFAULT_HOME_DATA / "opencode.db"),
            "auth_json_symlinked": False,
            "auth_source_exists": (DEFAULT_HOME_DATA / "auth.json").exists(),
        }
    return env, info


def _backup_dir() -> Path:
    shm = Path("/dev/shm")
    if shm.is_dir() and os.access(shm, os.W_OK):
        return shm
    rt = os.environ.get("XDG_RUNTIME_DIR")
    base = Path(rt) if rt else Path(tempfile.gettempdir())
    d = base / "qviendo"
    try:
        d.mkdir(parents=True, exist_ok=True)
        d.chmod(0o700)
    except OSError:
        d = Path(tempfile.gettempdir())
    return d


def cleanup_private_database(
    data_dir: str | Path | None = None,
    *,
    do_vacuum: bool = True,
    backup_dir: str | Path | None = None,
) -> dict:
    """Purge deleted-session residue from the private OpenCode DB/WAL.

    Steps: tmpfs backup (0600) → ``PRAGMA wal_checkpoint(TRUNCATE)`` → optional
    ``VACUUM`` → second checkpoint → unlink backup. Never touches the home DB.
    Returns only counts/status metadata (no DB content).
    """
    directory = Path(data_dir) if data_dir else _data_dir_for(private_data_home())
    db = directory / "opencode.db"
    result: dict = {
        "data_dir": str(directory),
        "db_exists": db.is_file(),
        "vacuumed": False,
        "backup_removed": False,
        "checkpoint": None,
        "error": None,
    }
    if not db.is_file():
        return result
    bdir = Path(backup_dir) if backup_dir else _backup_dir()
    bdir.mkdir(parents=True, exist_ok=True)
    fd, backup_path_str = tempfile.mkstemp(prefix="qviendo-opencode-backup-", suffix=".db", dir=str(bdir))
    os.close(fd)
    backup_path = Path(backup_path_str)
    try:
        os.chmod(backup_path, 0o600)
    except OSError:
        pass
    con = None
    try:
        con = sqlite3.connect(str(db), timeout=5.0)
        bcon = sqlite3.connect(str(backup_path))
        try:
            con.backup(bcon)
        finally:
            bcon.close()
        try:
            con.isolation_level = None
            pre = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            result["checkpoint"] = list(pre) if pre else None
            if do_vacuum:
                con.execute("VACUUM")
                result["vacuumed"] = True
            post = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            result["checkpoint_post"] = list(post) if post else None
        except sqlite3.Error as exc:
            result["error"] = f"sqlite cleanup error: {type(exc).__name__}"
    except sqlite3.Error as exc:
        result["error"] = f"sqlite open error: {type(exc).__name__}"
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
        try:
            backup_path.unlink()
            result["backup_removed"] = not backup_path.exists()
        except OSError:
            result["backup_removed"] = False
    return result


def _purge_private_logs(data_dir: Path) -> int:
    """Best-effort removal of private server log files (no content logged)."""
    removed = 0
    log_dir = data_dir / "log"
    if not log_dir.is_dir():
        return 0
    for p in log_dir.iterdir():
        if p.is_file():
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class DedicatedOpenCodeServer:
    """Owns a loopback ``opencode serve`` process using the private data dir."""

    def __init__(
        self,
        repo_root: str | Path,
        *,
        host: str = "127.0.0.1",
        port: int | None = None,
        data_home: str | Path | None = None,
        password: str | None = None,
        binary: str | None = None,
        startup_timeout: float = 25.0,
        sync_creds: bool = True,
    ) -> None:
        self.repo_root = Path(repo_root)
        self.host = host
        self.port = int(port or _free_port())
        self.data_home = Path(data_home) if data_home else private_data_home()
        self.password = password or secrets.token_urlsafe(18)
        self.binary = binary or OPENCODE_BINARY
        self.startup_timeout = float(startup_timeout)
        self.sync_creds = sync_creds
        self.proc: subprocess.Popen | None = None
        self.info: dict = {}
        self._client: JsonHttpClient | None = None
        self._lock = threading.Lock()

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _ensure_client(self) -> JsonHttpClient:
        if self._client is None:
            token = base64.b64encode(("opencode:" + self.password).encode()).decode()
            self._client = JsonHttpClient(self.base_url, auth_header="Basic " + token, timeout=30.0)
        return self._client

    def ensure_started(self) -> dict:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                return self.info
            return self._start_locked()

    def start(self) -> dict:
        return self.ensure_started()

    def _start_locked(self) -> dict:
        info = prepare_private_data_dir(self.data_home)
        cred_info = {"skipped": True}
        if self.sync_creds:
            cred_info = sync_credentials(self.data_home)
        env, env_info = build_dedicated_env(
            self.password,
            self.repo_root,
            base_env=os.environ,
            use_private=True,
            data_home=self.data_home,
        )
        self.info = {**env_info, "credentials": cred_info, "base_url": self.base_url, "port": self.port}
        self._client = None
        cmd = [
            self.binary,
            "serve",
            "--hostname",
            self.host,
            "--port",
            str(self.port),
            "--log-level",
            "none",
        ]
        try:
            self.proc = subprocess.Popen(
                cmd,
                env=env,
                cwd=str(self.repo_root),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            raise RuntimeError(f"no se pudo iniciar opencode dedicado: {exc}") from exc
        client = self._ensure_client()
        deadline = time.monotonic() + self.startup_timeout
        last_err = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                rc = self.proc.returncode
                self.proc = None
                raise RuntimeError(f"opencode dedicado terminó al iniciar (rc={rc})")
            try:
                status, _ = client.request("GET", "/api/model", timeout=2.0)
                if status == 200:
                    return self.info
                last_err = f"status {status}"
            except Exception as exc:  # noqa: BLE001
                last_err = type(exc).__name__
            time.sleep(0.2)
        raise RuntimeError(f"opencode dedicado no listo en {self.startup_timeout}s ({last_err})")

    def request(self, method: str, path: str, body=None, *, timeout: float | None = None, cancel_event=None):
        client = self._ensure_client()
        return client.request(method, path, body, timeout=timeout, cancel_event=cancel_event)

    def cancel(self) -> None:
        if self._client is not None:
            self._client.cancel()

    def cleanup_turn(self) -> dict:
        info = cleanup_private_database(_data_dir_for(self.data_home))
        info["logs_removed"] = _purge_private_logs(_data_dir_for(self.data_home))
        return info

    def refresh_credentials(self, force: bool = False) -> dict:
        """Re-sync private credentials when stale/forced and restart if running.

        Called before each brain turn (metadata-only check) and on auth errors.
        The main data dir is only read by ``opencode auth export``; on failure
        the running dedicated server is left untouched.
        """
        res = sync_credentials(self.data_home, force=force)
        if res.get("synced"):
            with self._lock:
                running = self.proc is not None and self.proc.poll() is None
            if running:
                self.stop()
        return res

    def stop(self) -> None:
        with self._lock:
            proc, self.proc = self.proc, None
        self._client = None
        if proc is None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=2)
        except Exception:
            pass

    def __del__(self) -> None:  # pragma: no cover
        try:
            self.stop()
        except Exception:
            pass


def _main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="qviendo private opencode data dir helper")
    ap.add_argument("--provision", action="store_true", help="sync OAuth credential into private data dir (silent)")
    ap.add_argument("--force", action="store_true", help="re-import credentials")
    ap.add_argument("--cleanup", action="store_true", help="run WAL cleanup/vacuum on private DB")
    args = ap.parse_args(argv)
    out: dict = {}
    rc = 0
    if args.provision:
        res = sync_credentials(force=args.force)
        out["provision"] = res
        if res.get("error") or (not res.get("synced") and not res.get("skipped")):
            rc = 1
    if args.cleanup:
        res = cleanup_private_database(_data_dir_for(private_data_home()))
        out["cleanup"] = res
        if res.get("error"):
            rc = 1
    if not out:
        out["info"] = prepare_private_data_dir()
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return rc


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())


__all__ = [
    "DEFAULT_HOME_DATA",
    "DEFAULT_PRIVATE_HOME",
    "DEFAULT_TMPFS_HOME",
    "DedicatedOpenCodeServer",
    "build_dedicated_env",
    "cleanup_private_database",
    "credentials_stale",
    "prepare_private_data_dir",
    "prepare_tmpfs_data_dir",
    "private_data_home",
    "sync_credentials",
]

"""Dedicated OpenCode server helper.

OpenCode v2.3.2 respects ``XDG_DATA_HOME`` for its data dir (DB/WAL, logs,
repos). We validated that pointing ``XDG_DATA_HOME`` at tmpfs
(``/dev/shm/qviendo-opencode``) moves DB/WAL/sessions there, but a fresh tmpfs
DB does not carry the refreshed opencode-go OAuth credential (auth.json alone
is stale and a model call fails with 401 api_key_expired). Therefore the default
is the normal home data dir; ``use_tmpfs=True`` is available for explicit
privacy probes/experiments.
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_TMPFS_HOME = "/dev/shm/qviendo-opencode"
DEFAULT_HOME_DATA = Path.home() / ".local" / "share" / "opencode"


def prepare_tmpfs_data_dir(
    tmpfs_home: str | Path = DEFAULT_TMPFS_HOME,
    home_data_dir: str | Path = DEFAULT_HOME_DATA,
    auth_source: str | Path | None = None,
) -> dict:
    """Create ``<tmpfs>/opencode`` and symlink OAuth auth.json (never copy/read)."""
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


def build_dedicated_env(
    password: str,
    repo_root: str | Path,
    tmpfs_home: str | Path = DEFAULT_TMPFS_HOME,
    base_env: dict[str, str] | None = None,
    use_tmpfs: bool = False,
) -> tuple[dict[str, str], dict]:
    """Build env for a dedicated OpenCode server using contrib/opencode profile."""
    repo = Path(repo_root)
    env = dict(os.environ if base_env is None else base_env)
    config_dir = repo / "contrib" / "opencode"
    env.update(
        {
            "OPENCODE_PASSWORD": password,
            "OPENCODE_CONFIG": str(config_dir / "qviendo.json"),
            "OPENCODE_CONFIG_DIR": str(config_dir),
        }
    )
    if use_tmpfs:
        info = prepare_tmpfs_data_dir(tmpfs_home)
        env["XDG_DATA_HOME"] = info["tmpfs_home"]
    else:
        env.pop("OPENCODE_DB", None)
        info = {
            "mode": "home",
            "tmpfs_home": None,
            "data_dir": str(DEFAULT_HOME_DATA),
            "db_path": str(DEFAULT_HOME_DATA / "opencode.db"),
            "auth_json_symlinked": False,
            "auth_source_exists": (DEFAULT_HOME_DATA / "auth.json").exists(),
        }
    return env, info


__all__ = [
    "DEFAULT_HOME_DATA",
    "DEFAULT_TMPFS_HOME",
    "build_dedicated_env",
    "prepare_tmpfs_data_dir",
]

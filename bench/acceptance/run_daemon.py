#!/usr/bin/env python3
"""Run an isolated qviendo daemon for the v1 acceptance harness.

Bypasses the global daemon.lock (the user's daemon owns it) and binds only to
the control/overlay sockets given by QVIENDO_CONTROL_SOCK/QVIENDO_OVERLAY_SOCK.
Does not touch the user's default daemon/socket.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from qviendo.daemon import Daemon  # noqa: E402
from qviendo.session import SessionLimits  # noqa: E402


def main() -> int:
    sock = os.environ.get("QVIENDO_CONTROL_SOCK")
    if not sock:
        print("QVIENDO_CONTROL_SOCK required", file=sys.stderr)
        return 2
    allow_no_evdev = os.environ.get("QVIENDO_ACCEPT_ALLOW_NO_EVDEV") == "1"
    confirm_timeout = float(os.environ.get("QVIENDO_ACCEPT_CONFIRM_TIMEOUT_S", "30"))
    limits = SessionLimits(confirm_timeout_s=confirm_timeout)
    daemon = Daemon(
        sock_path=sock,
        allow_no_evdev=allow_no_evdev,
        session_limits=limits,
    )
    if os.environ.get("QVIENDO_ACCEPT_DEBUG") == "1":
        import json as _json

        orig_default = daemon._default_session

        def _dbg_default(instruction, *args):
            sess = orig_default(instruction)
            exec_orig = sess.executor
            cap_orig = sess.capture_fn

            class _WrapExec:
                def execute_action(self, action, abort_event=None):
                    print("DBG_ACTION " + _json.dumps(action, ensure_ascii=False), flush=True)
                    res = exec_orig.execute_action(action, abort_event=abort_event)
                    print("DBG_RESULT " + _json.dumps(res, ensure_ascii=False, default=str), flush=True)
                    return res

                def __getattr__(self, name):
                    return getattr(exec_orig, name)

            def _cap(seq):
                f = cap_orig(seq)
                print(f"DBG_FRAME seq={seq} size={f.width}x{f.height} orig={f.orig_width}x{f.orig_height} bytes={len(f.jpeg)}", flush=True)
                try:
                    from pathlib import Path as _P
                    _P("/tmp/opencode").mkdir(parents=True, exist_ok=True)
                    (_P("/tmp/opencode") / f"dbg-frame-{seq}.jpg").write_bytes(f.jpeg)
                except Exception:
                    pass
                return f

            sess.executor = _WrapExec()
            sess.capture_fn = _cap
            return sess

        daemon.session_factory = _dbg_default
    return daemon.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())

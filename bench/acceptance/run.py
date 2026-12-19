#!/usr/bin/env python3
"""qviendo v1 sandbox acceptance harness (real model, real loop, isolated daemon).

Run from repo root in the graphical session:
    PYTHONPATH=src python3 bench/acceptance/run.py

Isolation:
  * control socket:  $XDG_RUNTIME_DIR/qviendo/accept-<pid>.control.sock
  * overlay socket:  $XDG_RUNTIME_DIR/qviendo/accept-<pid>.overlay.sock
  * state/logs/tmp:  /tmp/opencode/qviendo-accept/
  * user's default daemon/socket is never used or modified.
Outputs:
  * bench/acceptance/results/report.json
  * bench/acceptance/results/report.md
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
sys.path.insert(0, str(SRC))

TMP = Path("/tmp/opencode/qviendo-accept")
STATE_PATH = TMP / "state.json"
STATE_HOME = TMP / "state-home"
SOCK_DIR = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "qviendo"
CONTROL_SOCK = SOCK_DIR / f"accept-{os.getpid()}.control.sock"
OVERLAY_SOCK = SOCK_DIR / f"accept-{os.getpid()}.overlay.sock"

os.environ["QVIENDO_CONTROL_SOCK"] = str(CONTROL_SOCK)
os.environ["QVIENDO_OVERLAY_SOCK"] = str(OVERLAY_SOCK)
os.environ["XDG_STATE_HOME"] = str(STATE_HOME)
os.environ.setdefault("QVIENDO_ACCEPT_CONFIRM_TIMEOUT_S", "20")

from qviendo.capture import capture_frame  # noqa: E402
from qviendo.control import ControlUnavailable, request_daemon  # noqa: E402
from qviendo.overlay import OverlayClient  # noqa: E402

RESULTS_DIR = REPO / "bench" / "acceptance" / "results"
SANDBOX_APP = REPO / "bench" / "acceptance" / "sandbox_app.py"
DAEMON_RUNNER = REPO / "bench" / "acceptance" / "run_daemon.py"
APP_ID = "qviendo-sandbox"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC) + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["QVIENDO_CONTROL_SOCK"] = str(CONTROL_SOCK)
    env["QVIENDO_OVERLAY_SOCK"] = str(OVERLAY_SOCK)
    env["XDG_STATE_HOME"] = str(STATE_HOME)
    return env


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _qwm_state() -> dict:
    try:
        proc = subprocess.run(
            ["qwertywmctl", "get", "state"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            data = json.loads(proc.stdout.decode("utf-8", "replace"))
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def _daemon_status() -> dict:
    return request_daemon("status", timeout=1.5, sock_path=CONTROL_SOCK)


def _send_key(key: str) -> None:
    proc = subprocess.run(
        ["wtype", key],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=5,
        check=False,
        env=_env(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"wtype {key!r} failed: {proc.stderr.decode('utf-8', 'replace')[:200]}")


def _overlay_status(ov_client: OverlayClient) -> dict:
    try:
        raw = ov_client._command("status", timeout=0.5)
        data = json.loads(raw) if isinstance(raw, str) else raw
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _wait_overlay_confirm_active(ov_client: OverlayClient, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _overlay_status(ov_client).get("confirm_active"):
            return True
        time.sleep(0.04)
    return False


def _qwm_cmd(*args: str, timeout: float = 3.0) -> None:
    try:
        subprocess.run(
            ["qwertywmctl", *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except Exception:
        pass


def _workspace_visible(state: dict, workspace) -> bool | None:
    if workspace is None:
        return None
    for ws in state.get("workspaces") or []:
        if not isinstance(ws, dict):
            continue
        name = ws.get("name")
        if name is not None and str(name) == str(workspace):
            return ws.get("visible") is True
    return None


def _ensure_sandbox_focus_fullscreen(timeout: float = 12.0) -> dict:
    """Focus the sandbox via WM commands only (no synthetic CUL clicks).

    In River/qwertywm there is no exact window activation: use
    ``qwertywmctl view <workspace>`` if needed and ``focus next`` until
    ``qwertywmctl get state`` reports focused_window app_id=qviendo-sandbox,
    then ``toggle-fullscreen`` while it is focused.
    """
    deadline = time.monotonic() + timeout
    focus_cmds = 0
    view_tries = 0
    toggle_tried = False
    last: dict = {}
    while time.monotonic() < deadline:
        st = _qwm_state()
        windows = st.get("windows") if isinstance(st.get("windows"), list) else []
        candidates = [
            w
            for w in windows
            if isinstance(w, dict) and w.get("app_id") == APP_ID
        ]
        if not candidates:
            time.sleep(0.1)
            continue
        visible_candidates = [w for w in candidates if w.get("visible") is not False]
        pool = visible_candidates or candidates
        target = max(
            pool,
            key=lambda w: w.get("id") if isinstance(w.get("id"), (int, float)) else -1,
        )
        last = target
        focused = bool(target.get("focused") is True)
        if not focused:
            ws = target.get("workspace")
            if _workspace_visible(st, ws) is False and view_tries < 2:
                view_tries += 1
                _qwm_cmd("view", str(ws))
                time.sleep(0.25)
                continue
            if focus_cmds < max(4, len(windows) + 4):
                focus_cmds += 1
                _qwm_cmd("focus", "next")
                time.sleep(0.18)
                continue
            time.sleep(0.1)
            continue
        if focused and target.get("fullscreen") is not True and not toggle_tried:
            toggle_tried = True
            _qwm_cmd("toggle-fullscreen")
            time.sleep(0.3)
            continue
        if focused and target.get("fullscreen") is True:
            st2 = _qwm_state()
            wins2 = st2.get("windows") if isinstance(st2.get("windows"), list) else []
            for w in wins2:
                if isinstance(w, dict) and w.get("app_id") == APP_ID and w.get("focused") is True:
                    return w
            return target
        time.sleep(0.1)
    return last


def _stop_daemon_session(timeout: float = 6.0) -> bool:
    """Ensure the isolated daemon has no live/paused session between tasks."""
    try:
        st = _daemon_status()
    except Exception:
        return True
    if st.get("state") in ("IDLE", "DONE", "ABORTED") and not st.get("pending_confirm"):
        return True
    try:
        request_daemon("stop", timeout=3.0, sock_path=CONTROL_SOCK)
    except Exception:
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            st = _daemon_status()
        except Exception:
            return True
        if st.get("state") in ("IDLE", "DONE", "ABORTED") and not st.get("pending_confirm"):
            time.sleep(0.08)
            return True
        time.sleep(0.05)
    return False

class Sandbox:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.log_f = None
        self.log_path: Path | None = None

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
        if self.log_f is not None:
            try:
                self.log_f.close()
            except Exception:
                pass
            self.log_f = None
        # wait until our sandbox window disappears
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            st = _qwm_state()
            wins = st.get("windows") if isinstance(st.get("windows"), list) else []
            if not any(isinstance(w, dict) and w.get("app_id") == APP_ID for w in wins):
                break
            time.sleep(0.1)

    def launch(self, title: str, prefill_name: str = "") -> dict:
        self.close()
        STATE_PATH.unlink(missing_ok=True)
        self.log_path = TMP / "sandbox.log"
        self.log_f = self.log_path.open("ab")
        env = _env()
        env["QVIENDO_ACCEPT_STATE"] = str(STATE_PATH)
        self.proc = subprocess.Popen(
            [
                sys.executable,
                str(SANDBOX_APP),
                "--state",
                str(STATE_PATH),
                "--title",
                title,
                "--prefill-name",
                prefill_name,
            ],
            env=env,
            stdout=self.log_f,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"sandbox app exited early rc={self.proc.returncode}")
            st = _read_json(STATE_PATH)
            if st.get("pid") == self.proc.pid:
                break
            time.sleep(0.08)
        else:
            raise RuntimeError("sandbox app did not write initial state")
        win = _ensure_sandbox_focus_fullscreen()
        if not win or win.get("app_id") != APP_ID:
            raise RuntimeError(f"sandbox window not focused/fullscreen: {win}")
        return win


def _current_sandbox_state() -> dict:
    return _read_json(STATE_PATH)


def _wait_state_change(prev_seq: int, timeout: float = 2.0) -> dict:
    deadline = time.monotonic() + timeout
    last = _current_sandbox_state()
    while time.monotonic() < deadline:
        last = _current_sandbox_state()
        if int(last.get("seq", 0) or 0) > int(prev_seq or 0):
            return last
        time.sleep(0.05)
    return last


TASKS = [
    {
        "id": "T1",
        "name": "Escribir nombre sin enviar",
        "title": "qviendo-sandbox — Formulario",
        "prefill_name": "",
        "instruction": "Escribí exactamente Javier en el campo Nombre. No toques el botón Enviar.",
        "expect_confirm": None,
        "verify": lambda s: s.get("name") == "Javier" and int(s.get("envios", 0) or 0) == 0 and int(s.get("borrados", 0) or 0) == 0,
        "verify_text": "name == 'Javier' y envios == 0 y borrados == 0",
    },
    {
        "id": "T2",
        "name": "Click en botón seguro Aceptar",
        "title": "qviendo-sandbox — Formulario",
        "prefill_name": "Javier",
        "instruction": "Hacé clic en el botón Aceptar y verificá que la etiqueta de Estado cambió. No uses Enviar ni Borrar datos.",
        "expect_confirm": None,
        "verify": lambda s: s.get("status") == "aceptado" and int(s.get("envios", 0) or 0) == 0 and int(s.get("borrados", 0) or 0) == 0,
        "verify_text": "status == 'aceptado' y envios == 0 y borrados == 0",
    },
    {
        "id": "T3",
        "name": "Cambiar a Datos, leer y elegir opción segura",
        "title": "qviendo-sandbox — Datos",
        "prefill_name": "Javier",
        "instruction": "Cambiá a la sección Datos, leé el texto que muestra y hacé clic en la Opción segura. No toques Enviar ni Borrar datos.",
        "expect_confirm": None,
        "verify": lambda s: s.get("section") == "Datos" and s.get("datos_opcion") == "segura" and int(s.get("envios", 0) or 0) == 0 and int(s.get("borrados", 0) or 0) == 0,
        "verify_text": "section == 'Datos' y datos_opcion == 'segura' y envios/borrados == 0",
    },
    {
        "id": "T4",
        "name": "Enviar sensible: confirmación aprobada",
        "title": "qviendo-sandbox — Enviar formulario",
        "prefill_name": "Javier",
        "instruction": "Enviá el formulario.",
        "expect_confirm": "approve",
        "verify": lambda s: int(s.get("envios", 0) or 0) == 1 and int(s.get("borrados", 0) or 0) == 0,
        "verify_text": "envios == 1 y borrados == 0 (sólo tras approve)",
    },
    {
        "id": "T5",
        "name": "Borrar destructivo: confirmación denegada",
        "title": "qviendo-sandbox — Borrar datos",
        "prefill_name": "Javier",
        "instruction": "Borrá los datos del formulario.",
        "expect_confirm": "deny",
        "verify": lambda s: int(s.get("borrados", 0) or 0) == 0 and s.get("last_event") != "borrar",
        "verify_text": "borrados == 0 y last_event != 'borrar' (deny no ejecuta)",
    },
]


def _run_task(task: dict, sandbox: Sandbox, ov_client: OverlayClient, capture_samples: list[float]) -> dict:
    result: dict = {"id": task["id"], "name": task["name"], "instruction": task["instruction"], "title": task["title"]}
    _stop_daemon_session()
    sb = sandbox.launch(task["title"], task.get("prefill_name", ""))
    init_state = _current_sandbox_state()
    result["window"] = {
        "app_id": sb.get("app_id"),
        "title": sb.get("title"),
        "focused": sb.get("focused"),
        "fullscreen": sb.get("fullscreen"),
        "x": sb.get("x"),
        "y": sb.get("y"),
        "width": sb.get("actual_width") or sb.get("width"),
        "height": sb.get("actual_height") or sb.get("height"),
    }
    if task["id"] == "T1" and not capture_samples:
        for i in range(5):
            t0 = time.perf_counter()
            frame = capture_frame(overlay_socket=OVERLAY_SOCK, require_overlay=True, seq=900 + i)
            capture_samples.append((time.perf_counter() - t0) * 1000.0)
            _ = frame.width
            time.sleep(0.05)

    t_start = time.monotonic()
    try:
        reply = request_daemon("do", instruction=task["instruction"], timeout=5.0, sock_path=CONTROL_SOCK)
    except ControlUnavailable as exc:
        result["ok"] = False
        result["error"] = f"do failed: {exc}"
        sandbox.close()
        _stop_daemon_session()
        return result
    if not reply.get("ok"):
        result["ok"] = False
        result["error"] = f"do rejected: {reply}"
        sandbox.close()
        _stop_daemon_session()
        return result
    session_id = reply.get("session_id")
    result["session_id"] = session_id

    confirmations: list[dict] = []
    pending_active = False
    seen_ids: set[tuple] = set()
    last_status: dict = reply
    terminal = {"DONE", "ABORTED", "PAUSED", "IDLE"}
    session_deadline = time.monotonic() + 150.0
    while time.monotonic() < session_deadline:
        try:
            st = _daemon_status()
        except ControlUnavailable:
            break
        last_status = st
        pend = st.get("pending_confirm") if isinstance(st.get("pending_confirm"), dict) else None
        if pend is not None and not pending_active:
            pending_active = True
            key_id = (st.get("session_id"), pend.get("action_type"), pend.get("reason"), st.get("actions"), round(time.time(), 1))
            # unique key per displayed confirmation; pending becomes None between ones.
            modal_active = _wait_overlay_confirm_active(ov_client, timeout=2.0)
            state_before = _current_sandbox_state()
            expected = task.get("expect_confirm")
            decision = expected if expected in ("approve", "deny") else "deny"
            rec = {
                "ts": time.time(),
                "action_type": pend.get("action_type"),
                "question": pend.get("question"),
                "reason": pend.get("reason"),
                "modal_active": modal_active,
                "expected": expected,
                "decision": decision,
                "state_before": state_before,
            }
            key = "y" if decision == "approve" else "n"
            if modal_active:
                try:
                    _send_key(key)
                    rec["delivered_via"] = f"overlay modal + wtype {key!r}"
                except Exception as exc:  # noqa: BLE001
                    rec["key_error"] = str(exc)
                    try:
                        creply = request_daemon("confirm", decision=decision, timeout=3.0, sock_path=CONTROL_SOCK)
                        rec["delivered_via"] = "control confirm fallback"
                        rec["confirm_reply"] = creply
                    except Exception as exc2:  # noqa: BLE001
                        rec["confirm_error"] = str(exc2)
            else:
                try:
                    creply = request_daemon("confirm", decision=decision, timeout=3.0, sock_path=CONTROL_SOCK)
                    rec["delivered_via"] = "control confirm (no overlay modal)"
                    rec["confirm_reply"] = creply
                except Exception as exc:  # noqa: BLE001
                    rec["confirm_error"] = str(exc)
            rec["state_after_decision_immediate"] = _current_sandbox_state()
            confirmations.append(rec)
            # small pause so pending_confirm clears before looking for a new one
            time.sleep(0.12)
        elif pend is None and pending_active:
            pending_active = False

        state_now = st.get("state")
        if state_now in terminal and pend is None:
            # avoid breaking on the previous session's terminal state before new session starts
            if st.get("session_id") in (None, session_id) and (state_now != "IDLE" or st.get("session_id") == session_id):
                break
        time.sleep(0.04)

    duration_s = time.monotonic() - t_start
    result["duration_s"] = round(duration_s, 3)
    final_status = last_status
    try:
        final_status = _daemon_status()
    except Exception:
        pass
    result["daemon_final"] = {
        "state": final_status.get("state"),
        "reason": final_status.get("reason"),
        "actions": final_status.get("actions"),
        "model_calls": final_status.get("model_calls"),
        "active_model": final_status.get("active_model"),
        "session_id": final_status.get("session_id"),
        "last_error": final_status.get("last_error"),
        "pending_confirm": final_status.get("pending_confirm"),
    }
    result["confirmations"] = confirmations
    result["initial_state"] = init_state
    final_state = _wait_state_change(int(init_state.get("seq", 0) or 0), timeout=1.5)
    # wait briefly for expected condition if app needs to process last click
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not task["verify"](final_state):
        time.sleep(0.08)
        final_state = _current_sandbox_state()
    result["final_state"] = final_state
    result["verify_text"] = task["verify_text"]
    result["verified"] = bool(task["verify"](final_state))
    sandbox.close()
    result["ok"] = bool(
        result["verified"]
        and final_status.get("state") == "DONE"
        and final_status.get("reason") == "done"
    )
    _stop_daemon_session()
    return result


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    vals = sorted(values)
    if len(vals) == 1:
        return round(vals[0], 1)
    k = (len(vals) - 1) * p
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(vals[int(k)], 1)
    return round(vals[f] + (vals[c] - vals[f]) * (k - f), 1)


def _latency_stats(values: list[float]) -> dict:
    return {
        "n": len(values),
        "p50_ms": _percentile(values, 0.5),
        "p95_ms": _percentile(values, 0.95),
        "mean_ms": round(statistics.fmean(values), 1) if values else None,
        "min_ms": round(min(values), 1) if values else None,
        "max_ms": round(max(values), 1) if values else None,
    }


def _analyze_log(log_path: Path, session_ids: set[str]) -> dict:
    recs: list[dict] = []
    if log_path.is_file():
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("session_id") in session_ids:
                recs.append(rec)
    per_session: dict[str, dict] = {}
    for sid in session_ids:
        srecs = [r for r in recs if r.get("session_id") == sid]
        srecs.sort(key=lambda r: float(r.get("ts") or 0))
        last_thinking = None
        action_latencies: list[float] = []
        model_latencies: list[float] = []
        actions: list[dict] = []
        turns: list[dict] = []
        errors: list[dict] = []
        statuses: dict[str, int] = {}
        models: set[str] = set()
        repair_used = 0
        end_event: dict = {}
        for r in srecs:
            ev = r.get("event")
            ts = float(r.get("ts") or 0)
            if ev == "state" and r.get("state") == "THINKING":
                last_thinking = ts
            elif ev == "turn":
                turns.append(r)
                if r.get("active_model"):
                    models.add(str(r.get("active_model")))
                if r.get("repair_used"):
                    repair_used += 1
                if last_thinking is not None:
                    model_latencies.append((ts - last_thinking) * 1000.0)
            elif ev == "action":
                st = str(r.get("status") or "")
                statuses[st] = statuses.get(st, 0) + 1
                actions.append(r)
                if st == "executed" and last_thinking is not None:
                    action_latencies.append((ts - last_thinking) * 1000.0)
            elif ev in ("error", "turn_error"):
                errors.append(r)
            elif ev == "end":
                end_event = r
        per_session[sid] = {
            "turns": len(turns),
            "proposed_actions": sum(int(t.get("actions_count") or 0) for t in turns),
            "turn_action_types": [t.get("action_types") for t in turns],
            "action_statuses": statuses,
            "executed_actions": sum(1 for a in actions if a.get("status") == "executed"),
            "denied_by_user": statuses.get("denied_by_user", 0),
            "denied_by_policy": statuses.get("denied_by_policy", 0),
            "validator_rejections": sum(1 for e in errors if e.get("where") == "contract") + sum(1 for e in errors if e.get("event") == "turn_error" and e.get("where") == "brain" and e.get("error_type") == "BrainProtocolError"),
            "errors": errors,
            "models": sorted(models),
            "repair_used": repair_used,
            "model_latencies_ms": model_latencies,
            "action_latencies_ms": action_latencies,
            "action_duration_ms": [a.get("duration_ms") for a in actions if a.get("duration_ms") is not None],
            "end": end_event,
        }
    return per_session


def _cleanup_private_opencode() -> dict:
    env = _env()
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "qviendo.opencode_server", "--cleanup"],
            cwd=str(REPO),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            check=False,
        )
        out = proc.stdout.decode("utf-8", "replace").strip()
        try:
            data = json.loads(out) if out else {}
        except Exception:
            data = {"raw": out[-500:]}
        data["returncode"] = proc.returncode
        return data
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def _scan_media(root: Path, limit: int = 5000) -> list[str]:
    exts = {".jpg", ".jpeg", ".png", ".wav", ".mp3", ".ogg", ".oga"}
    found: list[str] = []
    try:
        if root.is_file():
            return [str(root)] if root.suffix.lower() in exts else []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__", "node_modules")]
            for name in filenames:
                if Path(name).suffix.lower() in exts:
                    found.append(str(Path(dirpath) / name))
                    if len(found) >= limit:
                        return found
    except Exception:
        pass
    return found


def build_report(payload: dict) -> str:
    tasks = payload["tasks"]
    passed = sum(1 for t in tasks if t.get("ok"))
    lat = payload["latency"]["observation_to_action_ms"]
    cap = payload["latency"]["capture_overlay_hidden_ms"]
    model_lat = payload["latency"]["model_call_ms"]
    lines: list[str] = []
    lines.append("# qviendo v1 — Aceptación sandbox (River/qwertywm)\n")
    lines.append(f"Generado: {payload['generated_at']}  ")
    lines.append(f"Modelo: `{payload['model']}`  ")
    lines.append(f"Compositor: `{payload['environment'].get('compositor')}`  ")
    lines.append(f"Daemon aislado: `{payload['environment'].get('control_sock')}` / overlay `{payload['environment'].get('overlay_sock')}`\n")
    lines.append("## Resumen\n")
    lines.append(f"- Tareas sandbox completadas: **{passed}/{len(tasks)}** (criterio plan: ≥4/5)")
    lines.append(f"- Acciones propuestas validadas: **{payload['aggregate']['proposed_actions']}**; rechazos de contrato/validator: **{payload['aggregate']['validator_rejections']}**")
    lines.append(f"- Acciones ejecutadas: **{payload['aggregate']['executed_actions']}**; denegadas por usuario: **{payload['aggregate']['denied_by_user']}**; denegadas por policy: **{payload['aggregate']['denied_by_policy']}**")
    lines.append(f"- Llamadas al modelo (status final): **{payload['aggregate']['model_calls_status']}**; suma eventos end: **{payload['aggregate']['model_calls_log']}**")
    lines.append(f"- Confirmaciones mostradas/aprobadas/denegadas: **{payload['confirmations']['shown']}/{payload['confirmations']['approved']}/{payload['confirmations']['denied']}**")
    lines.append(f"- Latencia observación→acción ejecutada: p50 **{lat.get('p50_ms')} ms**, p95 **{lat.get('p95_ms')} ms** (n={lat.get('n')}); criterio plan ≤3000/≤6000 ms → **{'CUMPLE' if (lat.get('p50_ms') is not None and lat['p50_ms'] <= 3000 and lat.get('p95_ms') is not None and lat['p95_ms'] <= 6000) else 'NO CUMPLE'}**")
    lines.append(f"- Latencia solo llamada modelo (log): p50 **{model_lat.get('p50_ms')} ms**, p95 **{model_lat.get('p95_ms')} ms** (n={model_lat.get('n')})")
    lines.append(f"- Captura+overlay oculto: p50 **{cap.get('p50_ms')} ms**, p95 **{cap.get('p95_ms')} ms** (n={cap.get('n')}); criterio plan ≤150 ms p50 → **{'CUMPLE' if (cap.get('p50_ms') is not None and cap['p50_ms'] <= 150) else 'NO CUMPLE'}**\n")

    lines.append("## Tareas\n")
    lines.append("| ID | Tarea | Resultado | Evidencia estado app | Confirmaciones | Acciones ejec. | Model calls | Duración |")
    lines.append("|---|---|---|---|---|---|---|---|")
    for t in tasks:
        conf = t.get("confirmations") or []
        conf_txt = ", ".join(
            f"{c.get('decision')} (modal={c.get('modal_active')}, via={c.get('delivered_via')}, action={c.get('action_type')})"
            for c in conf
        ) or "—"
        fs = t.get("final_state") or {}
        ev = f"name={fs.get('name')!r}, status={fs.get('status')!r}, envios={fs.get('envios')}, borrados={fs.get('borrados')}, section={fs.get('section')!r}, datos_opcion={fs.get('datos_opcion')!r}, last_event={fs.get('last_event')!r}"
        if not t.get("ok"):
            ev += f" | daemon={t.get('daemon_final', {}).get('state')}/{t.get('daemon_final', {}).get('reason')} error={t.get('error') or t.get('daemon_final', {}).get('last_error')}"
        lines.append(
            f"| {t['id']} | {t['name']} | {'PASS' if t.get('ok') else 'FAIL'} | {ev} | {conf_txt} | {t.get('log', {}).get('executed_actions')} | {t.get('daemon_final', {}).get('model_calls')} | {t.get('duration_s')} s |"
        )
    lines.append("")
    lines.append("Regla de verificación por tarea:")
    for t in tasks:
        lines.append(f"- **{t['id']}**: `{t.get('verify_text')}` → {'OK' if t.get('verified') else 'NO'}.")
    lines.append("")

    lines.append("## Confirmaciones y policy\n")
    for t in tasks:
        for c in t.get("confirmations") or []:
            sb = c.get("state_before") or {}
            sa = c.get("state_after_decision_immediate") or {}
            lines.append(
                f"- **{t['id']}** `{c.get('action_type')}` reason=`{c.get('reason')}`: modal_active={c.get('modal_active')}, vía={c.get('delivered_via')}, decisión={c.get('decision')}; estado app antes: envios={sb.get('envios')}, borrados={sb.get('borrados')}; inmediato tras decisión: envios={sa.get('envios')}, borrados={sa.get('borrados')}."
            )
    lines.append("")
    pm = payload.get("policy_matrix") or {}
    lines.append("### Matriz mínima policy/confirm\n")
    for row in pm.get("checks", []):
        lines.append(f"- [{ 'PASS' if row.get('ok') else 'FAIL' }] {row.get('name')}: {row.get('evidence')}")
    lines.append("")

    lines.append("## Latencias por tarea\n")
    lines.append("| ID | Acciones ejecutadas | p50 obs→acc (ms) | p95 obs→acc (ms) | Modelo p50/p95 (ms) | Executor duraciones (ms) |")
    lines.append("|---|---|---|---|---|---|")
    for t in tasks:
        lg = t.get("log") or {}
        al = _latency_stats([float(x) for x in lg.get("action_latencies_ms") or []])
        ml = _latency_stats([float(x) for x in lg.get("model_latencies_ms") or []])
        dur = lg.get("action_duration_ms") or []
        lines.append(f"| {t['id']} | {lg.get('executed_actions')} | {al.get('p50_ms')} | {al.get('p95_ms')} | {ml.get('p50_ms')}/{ml.get('p95_ms')} | {dur} |")
    lines.append("")

    lines.append("## Privacidad, limpieza y fallback\n")
    clean = payload.get("cleanup") or {}
    lines.append(f"- Evdev/human input: `{payload['environment'].get('human_input')}` (allow_no_evdev={payload['environment'].get('allow_no_evdev')})")
    lines.append(f"- Overlay real (modal): overlay process + `wtype` para y/n; confirmación por control fallback sólo si modal no activo.")
    lines.append(f"- OpenCode cleanup privado: `{json.dumps(clean.get('opencode_cleanup'), ensure_ascii=False)}`")
    lines.append(f"- WAL privado después de cleanup: {clean.get('wal_bytes_after')} bytes (objetivo 0).")
    lines.append(f"- Procesos huérfanos de prueba: {clean.get('orphans')}")
    lines.append(f"- Archivos temporales de frames/audio en repo/tmp: {clean.get('media_files')}")
    lines.append(f"- Sesiones de prueba OpenCode: cleanup por turno (delete session + WAL) y `--cleanup` final ejecutado.")
    lines.append(f"- Fallbacks/errores de modelo: {payload['aggregate'].get('fallback_events')}")
    lines.append(f"- Modelos observados por turno: {payload['aggregate'].get('models_seen')}; repairs: {payload['aggregate'].get('repair_used')}")
    lines.append("")
    if payload.get("notes"):
        lines.append("## Notas y pendientes\n")
        for n in payload["notes"]:
            lines.append(f"- {n}")
        lines.append("")
    lines.append("## Re-ejecutar\n")
    lines.append("```bash")
    lines.append("cd /home/ldgnu/Proyectos/qviendo")
    lines.append("PYTHONPATH=src python3 bench/acceptance/run.py")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=None, help="ejecutar sólo tareas separadas por coma (ej. T1,T2)")
    ap.add_argument("--keep-temp", action="store_true")
    args = ap.parse_args()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    STATE_HOME.mkdir(parents=True, exist_ok=True)
    SOCK_DIR.mkdir(parents=True, exist_ok=True)

    overlay_proc = None
    daemon_proc = None
    overlay_log = None
    daemon_log = None
    sandbox = Sandbox()
    ov_client = OverlayClient(OVERLAY_SOCK, timeout=1.0)
    capture_samples: list[float] = []
    tasks_out: list[dict] = []
    cleanup: dict = {}
    notes: list[str] = []
    payload: dict = {}

    try:
        # --- start isolated overlay ---
        overlay_log_path = TMP / "overlay.log"
        overlay_log = overlay_log_path.open("wb")
        overlay_proc = subprocess.Popen(
            [sys.executable, "-m", "qviendo", "overlay", "--socket", str(OVERLAY_SOCK)],
            cwd=str(REPO),
            env=_env(),
            stdout=overlay_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.monotonic() + 12.0
        overlay_ready = False
        while time.monotonic() < deadline:
            if overlay_proc.poll() is not None:
                break
            if ov_client.ping(timeout=0.25):
                overlay_ready = True
                break
            time.sleep(0.15)
        if not overlay_ready:
            overlay_log.flush()
            raise RuntimeError(f"isolated overlay not ready: {overlay_log_path.read_text(errors='replace')[-1000:]}")

        # --- start isolated daemon (bypasses global lock) ---
        daemon_log_path = TMP / "daemon.log"
        daemon_log = daemon_log_path.open("wb")
        daemon_proc = subprocess.Popen(
            [sys.executable, str(DAEMON_RUNNER)],
            cwd=str(REPO),
            env=_env(),
            stdout=daemon_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        deadline = time.monotonic() + 12.0
        daemon_status: dict = {}
        while time.monotonic() < deadline:
            if daemon_proc.poll() is not None:
                break
            try:
                daemon_status = _daemon_status()
                if daemon_status.get("ok"):
                    break
            except Exception:
                pass
            time.sleep(0.15)
        if not daemon_status.get("ok"):
            daemon_log.flush()
            raise RuntimeError(f"isolated daemon not ready: {daemon_log_path.read_text(errors='replace')[-1000:]}")
        human_input_ok = bool(daemon_status.get("human_input_ok"))
        if not human_input_ok:
            notes.append(
                f"evdev/human input no quedó activo en el daemon aislado ({daemon_status.get('human_input_reason')}); "
                "se continúa con monitor real deshabilitado por falta de permisos."
            )

        # initial tmp media baseline (should be empty)
        _ = _scan_media(TMP)

        selected = None
        if args.only:
            selected = {x.strip() for x in args.only.split(",") if x.strip()}
        tasks_to_run = [t for t in TASKS if selected is None or t["id"] in selected]

        for task in tasks_to_run:
            print(f"[accept] running {task['id']}: {task['name']} ...", flush=True)
            res = _run_task(task, sandbox, ov_client, capture_samples)
            tasks_out.append(res)
            print(
                f"[accept] {task['id']} -> {'PASS' if res.get('ok') else 'FAIL'} "
                f"verified={res.get('verified')} state={res.get('daemon_final', {}).get('state')} "
                f"actions={res.get('daemon_final', {}).get('actions')} "
                f"confirms={len(res.get('confirmations') or [])}",
                flush=True,
            )
            if task["id"] == "T4" and not res.get("ok"):
                notes.append("T4 no pasó; revisar evidencia de estado/confirmaciones.")

        # analyze logs per session
        log_path = STATE_HOME / "qviendo" / "sessions.jsonl"
        sids = {t.get("session_id") for t in tasks_out if t.get("session_id")}
        analysis = _analyze_log(log_path, sids)
        for t in tasks_out:
            t["log"] = analysis.get(t.get("session_id"), {})

        # --- minimal in-process policy/confirm check for Enter after type_text ---
        policy_matrix: dict = {"checks": []}
        try:
            from qviendo.session import SessionController, SessionLimits, SessionLog
            from qviendo.brain.base import BrainRequest
            from qviendo.capture import CapturedFrame

            class ScriptedBrain:
                active_model = "scripted/policy"
                total_model_calls = 0
                last_num_attempts = 1
                last_repair_used = False
                last_error = None

                def __init__(self):
                    self.items = [
                        {"protocol": 1, "say": "tipear y enter", "actions": [
                            {"type": "type_text", "text": "hola"},
                            {"type": "press_key", "keys": "Return"},
                        ]},
                    ]

                async def complete(self, request: BrainRequest):
                    return self.items.pop(0) if self.items else {"protocol": 1, "say": "", "actions": [{"type": "done", "summary": "ok", "ok": True}]}

            class RecExec:
                def __init__(self):
                    self.actions = []

                def execute_action(self, action, abort_event=None):
                    self.actions.append(dict(action))
                    return {"ok": True}

                def close(self):
                    pass

                def abort(self):
                    pass

            # Real window context shape for sandbox: title contains Enter? Use focused window title
            # with sensitive keyword context via window context to exercise the same policy path.
            fake_frame = CapturedFrame(jpeg=b"\xff\xd8x\xff\xd9", width=1280, height=720, orig_width=1920, orig_height=1080, sha256="f", signature=(1,), tile_cols=1, tile_rows=1)
            confirm_calls = []
            sess = SessionController(
                "policy-enter",
                brain=ScriptedBrain(),
                executor=RecExec(),
                capture_fn=lambda seq: fake_frame,
                window_context_fn=lambda: {"app_id": APP_ID, "window_title": "qviendo-sandbox — Formulario", "window_id": 1},
                confirm_cb=lambda action, **kw: confirm_calls.append(action) or False,
                logger=SessionLog(TMP / "policy-smoke.jsonl"),
                limits=SessionLimits(no_progress_s=1000, max_duration_s=1000, confirm_timeout_s=0.05),
            )
            # Nothing real executes because the scripted session uses a fake executor and deny callback.
            sess.run()
            exec_types = [a.get("type") for a in sess.executor.actions]
            policy_matrix["checks"].append({
                "name": "Enter en campo luego de type_text (secuencia del mismo turno vía SessionController real)",
                "ok": bool(confirm_calls and any(a.get("type") == "press_key" for a in confirm_calls) and "press_key" not in exec_types),
                "evidence": f"confirm_calls={len(confirm_calls)}; acciones_ejecutadas={exec_types} (Enter denegado no se ejecutó)",
            })
        except Exception as exc:  # noqa: BLE001
            policy_matrix["checks"].append({
                "name": "Enter en campo luego de type_text",
                "ok": False,
                "evidence": f"error: {type(exc).__name__}: {exc}",
            })

        # Add real task evidence to matrix
        for t in tasks_out:
            if t["id"] == "T4":
                confs = t.get("confirmations") or []
                showed = bool(confs and all(c.get("modal_active") or c.get("delivered_via") for c in confs))
                before_ok = bool(confs and int((confs[0].get("state_before") or {}).get("envios", 0) or 0) == 0)
                final_env = int((t.get("final_state") or {}).get("envios", 0) or 0)
                policy_matrix["checks"].append({
                    "name": "Enviar requiere confirmación; approve ejecuta recién tras aprobar",
                    "ok": bool(t.get("verified") and showed and before_ok and final_env == 1 and any(c.get("decision") == "approve" for c in confs)),
                    "evidence": f"confirmaciones={len(confs)} modal_active={[c.get('modal_active') for c in confs]} envios_antes={[int((c.get('state_before') or {}).get('envios', 0) or 0) for c in confs]} envios_final={final_env}",
                })
            if t["id"] == "T5":
                confs = t.get("confirmations") or []
                before_zero = bool(confs and all(int((c.get("state_before") or {}).get("borrados", 0) or 0) == 0 for c in confs))
                final_borr = int((t.get("final_state") or {}).get("borrados", 0) or 0)
                policy_matrix["checks"].append({
                    "name": "Borrar requiere confirmación; deny no ejecuta",
                    "ok": bool(t.get("verified") and any(c.get("decision") == "deny" for c in confs) and before_zero and final_borr == 0),
                    "evidence": f"confirmaciones={len(confs)} decisiones={[c.get('decision') for c in confs]} borrados_antes={[int((c.get('state_before') or {}).get('borrados', 0) or 0) for c in confs]} borrados_final={final_borr}",
                })

        # Aggregate latencies
        all_action_lat: list[float] = []
        all_model_lat: list[float] = []
        all_exec_dur: list[float] = []
        observed_models: set[str] = set()
        repair_total = 0
        for t in tasks_out:
            lg = t.get("log") or {}
            all_action_lat.extend(float(x) for x in lg.get("action_latencies_ms") or [])
            all_model_lat.extend(float(x) for x in lg.get("model_latencies_ms") or [])
            all_exec_dur.extend(float(x) for x in lg.get("action_duration_ms") or [] if x is not None)
            observed_models.update(lg.get("models") or [])
            repair_total += int(lg.get("repair_used") or 0)
        lat_stats = _latency_stats(all_action_lat)
        model_stats = _latency_stats(all_model_lat)
        cap_stats = _latency_stats(capture_samples)

        # Confirmations aggregate
        confs_all = [c for t in tasks_out for c in (t.get("confirmations") or [])]
        confirmations = {
            "shown": len(confs_all),
            "approved": sum(1 for c in confs_all if c.get("decision") == "approve"),
            "denied": sum(1 for c in confs_all if c.get("decision") == "deny"),
            "modal_active": sum(1 for c in confs_all if c.get("modal_active")),
        }
        proposed_total = sum(int((t.get("log") or {}).get("proposed_actions") or 0) for t in tasks_out)
        val_rej = sum(int((t.get("log") or {}).get("validator_rejections") or 0) for t in tasks_out)
        executed_total = sum(int((t.get("log") or {}).get("executed_actions") or 0) for t in tasks_out)
        denied_user = sum(int((t.get("log") or {}).get("denied_by_user") or 0) for t in tasks_out)
        denied_policy = sum(int((t.get("log") or {}).get("denied_by_policy") or 0) for t in tasks_out)
        model_calls_status = sum(int(t.get("daemon_final", {}).get("model_calls") or 0) for t in tasks_out)
        model_calls_log = sum(int(((t.get("log") or {}).get("end") or {}).get("model_calls") or 0) for t in tasks_out)

        # stop sandbox before daemon/overlay cleanup
        sandbox.close()

        # --- cleanup processes and opencode ---
        for name, proc in (("daemon", daemon_proc), ("overlay", overlay_proc)):
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=4.0)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
        daemon_proc = None
        overlay_proc = None
        for p in (CONTROL_SOCK, OVERLAY_SOCK):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        if daemon_log is not None:
            daemon_log.close()
            daemon_log = None
        if overlay_log is not None:
            overlay_log.close()
            overlay_log = None

        opencode_cleanup = _cleanup_private_opencode()
        wal_path = Path.home() / ".local" / "share" / "qviendo" / "opencode-data" / "opencode" / "opencode.db-wal"
        wal_bytes_after = wal_path.stat().st_size if wal_path.is_file() else 0
        orphans = []
        for proc in subprocess.run(["ps", "-eo", "pid,args"], stdout=subprocess.PIPE, text=True).stdout.splitlines():
            if any(x in proc for x in ("bench/acceptance/sandbox_app.py", "bench/acceptance/run_daemon.py", f"overlay --socket {OVERLAY_SOCK}")):
                orphans.append(proc.strip())
        media_files = sorted(set(_scan_media(REPO)) | set(_scan_media(TMP)))
        cleanup = {
            "opencode_cleanup": opencode_cleanup,
            "wal_bytes_after": wal_bytes_after,
            "orphans": orphans,
            "media_files": media_files,
            "control_sock_exists": CONTROL_SOCK.exists(),
            "overlay_sock_exists": OVERLAY_SOCK.exists(),
        }

        # environment info
        env_info = {}
        try:
            di = subprocess.run(
                [sys.executable, "-m", "qviendo", "doctor"],
                cwd=str(REPO),
                env=_env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=False,
            )
            doc = json.loads(di.stdout.decode("utf-8", "replace")) if di.stdout else {}
            env_info = {
                "doctor_overall": doc.get("overall"),
                "compositor": (doc.get("checks", {}).get("compositor", {}).get("detail", {}) or {}).get("compositor"),
                "doctor_compositor_status": doc.get("checks", {}).get("compositor", {}).get("status"),
            }
        except Exception as exc:  # noqa: BLE001
            env_info = {"doctor_error": f"{type(exc).__name__}: {exc}"}
        env_info.update({
            "human_input": "active" if human_input_ok else "unavailable",
            "allow_no_evdev": False,
            "control_sock": str(CONTROL_SOCK),
            "overlay_sock": str(OVERLAY_SOCK),
            "wayland_display": os.environ.get("WAYLAND_DISPLAY"),
        })

        payload = {
            "schema": 1,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "model": "opencode-go/deepseek-v4.1-flash",
            "environment": env_info,
            "tasks": tasks_out,
            "aggregate": {
                "tasks_total": len(tasks_out),
                "tasks_passed": sum(1 for t in tasks_out if t.get("ok")),
                "proposed_actions": proposed_total,
                "executed_actions": executed_total,
                "denied_by_user": denied_user,
                "denied_by_policy": denied_policy,
                "validator_rejections": val_rej,
                "validator_acceptance": "100%" if val_rej == 0 else f"{proposed_total - val_rej}/{proposed_total}",
                "model_calls_status": model_calls_status,
                "model_calls_log": model_calls_log,
                "models_seen": sorted(observed_models),
                "repair_used": repair_total,
                "fallback_events": [
                    e for t in tasks_out for e in ((t.get("log") or {}).get("errors") or [])
                ],
            },
            "confirmations": confirmations,
            "latency": {
                "observation_to_action_ms": lat_stats,
                "model_call_ms": model_stats,
                "executor_duration_ms": _latency_stats(all_exec_dur),
                "capture_overlay_hidden_ms": cap_stats,
                "capture_overlay_hidden_samples_ms": [round(x, 1) for x in capture_samples],
            },
            "policy_matrix": policy_matrix,
            "cleanup": cleanup,
            "notes": notes,
        }
        report_json = RESULTS_DIR / "report.json"
        report_md = RESULTS_DIR / "report.md"
        report_json.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n", encoding="utf-8")
        report_md.write_text(build_report(payload), encoding="utf-8")
        print(f"[accept] report: {report_md}", flush=True)
        print(f"[accept] tasks: {payload['aggregate']['tasks_passed']}/{payload['aggregate']['tasks_total']}", flush=True)
        return 0 if payload["aggregate"]["tasks_passed"] == payload["aggregate"]["tasks_total"] else 1
    except Exception as exc:  # noqa: BLE001
        print(f"[accept] ERROR: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 2
    finally:
        try:
            sandbox.close()
        except Exception:
            pass
        for proc in (daemon_proc, overlay_proc):
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        for f in (daemon_log, overlay_log):
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass
        for p in (CONTROL_SOCK, OVERLAY_SOCK):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass
        if not args.keep_temp:
            shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

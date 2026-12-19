"""qviendo daemon: control socket + single-flight text session loop (v1a).

Control commands (one JSON object per line over
``$XDG_RUNTIME_DIR/qviendo/control.sock``):
  do <text> | status | stop | confirm <approve|deny> | resume |
  hotkey toggle|mode

The daemon owns the session thread, pending confirmation, optional read-only
human input monitor (evdev) and SIGINT/SIGTERM kill switch.
"""
from __future__ import annotations

import fcntl
import json
import os
import selectors
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .audio import AudioError, AudioRecorder
from .config import (
    CAPTURE_MODES,
    SESSION_MODES,
    control_socket_path,
    default_capture_mode,
    ensure_runtime_dir,
    load_voice_mode,
    overlay_socket_path,
    runtime_dir,
    save_voice_mode,
)
from .control import ControlUnavailable, request_daemon
from .overlay import OverlayClient
from .state import RuntimeStatus
from .stt import STTError, get_stt


def is_running(timeout: float = 0.4) -> bool:
    try:
        request_daemon("status", timeout=timeout)
        return True
    except ControlUnavailable:
        return False


def _overlay_state() -> str:
    client = OverlayClient(overlay_socket_path(), timeout=0.25)
    try:
        return "running" if client.ping(timeout=0.25) else "stopped"
    except Exception:
        return "stopped"


@dataclass
class PendingConfirm:
    event: threading.Event = field(default_factory=threading.Event)
    approved: bool | None = None
    question: str | None = None
    reason: str | None = None
    action_type: str | None = None
    overlay_modal_active: bool = False


@dataclass
class _VoiceJob:
    id: int
    recorder: object
    cancel_event: threading.Event = field(default_factory=threading.Event)
    stop_event: threading.Event = field(default_factory=threading.Event)
    cancelled: bool = False
    thread: threading.Thread | None = None


class Daemon:
    def __init__(
        self,
        sock_path: Path | str | None = None,
        *,
        session_factory=None,
        enable_human_input: bool = True,
        allow_no_evdev: bool = False,
        repo_root: str | Path | None = None,
        session_limits=None,
        overlay_client=None,
        recorder_factory=None,
        stt=None,
        stt_factory=None,
        voice_max_seconds: float = 20.0,
        voice_no_voice_seconds: float = 5.0,
        voice_silence_seconds: float = 0.8,
        voice_language: str = "es",
        overlay_autostart: bool = True,
        overlay_start_timeout: float = 3.0,
    ) -> None:
        self.sock_path = Path(sock_path) if sock_path else control_socket_path()
        self._overlay_client = overlay_client
        self.session_factory = session_factory
        self.enable_human_input = enable_human_input
        self.allow_no_evdev = bool(allow_no_evdev)
        self.repo_root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[2]
        self.session_limits = session_limits
        self._recorder_factory = recorder_factory
        self._stt = stt
        self._stt_factory = stt_factory
        self.voice_max_seconds = float(voice_max_seconds)
        self.voice_no_voice_seconds = float(voice_no_voice_seconds)
        self.voice_silence_seconds = float(voice_silence_seconds)
        self.voice_language = str(voice_language or "es")
        self._overlay_autostart = bool(overlay_autostart)
        self._overlay_start_timeout = float(overlay_start_timeout)
        self._overlay_proc = None
        self._overlay_lock = threading.Lock()
        self._panel_open = False
        self.status = RuntimeStatus(
            pid=os.getpid(),
            overlay=_overlay_state(),
            mode=load_voice_mode(),
        )
        self._status_lock = threading.Lock()
        self._lock = threading.Lock()
        self._session = None
        self._session_thread: threading.Thread | None = None
        self._pending_confirm: PendingConfirm | None = None
        self._brain = None
        self._stop_event = threading.Event()
        self._server_sock: socket.socket | None = None
        self._signal_handled = False
        self._human_monitor = None
        self._human_thread: threading.Thread | None = None
        self._human_input_ok = False
        self._human_input_reason = "not started"
        self._pending_abort_reason: str | None = None
        self._voice_lock = threading.Lock()
        self._voice_job: _VoiceJob | None = None
        self._voice_seq = 0
        self._voice_state = "idle"  # idle | starting | listening | transcribing

    def is_running(self, timeout: float = 0.4) -> bool:
        """True if a daemon answers on THIS daemon's configured control socket."""
        try:
            request_daemon("status", timeout=timeout, sock_path=self.sock_path)
            return True
        except ControlUnavailable:
            return False

    def _overlay_client_or_default(self) -> OverlayClient:
        if self._overlay_client is not None:
            return self._overlay_client
        return OverlayClient(overlay_socket_path(), timeout=0.4)

    def _overlay_ping(self, timeout: float = 0.2) -> bool:
        if self._overlay_client is not None:
            try:
                return bool(self._overlay_client.ping(timeout=timeout))
            except Exception:
                return False
        try:
            return bool(OverlayClient(overlay_socket_path(), timeout=timeout).ping(timeout=timeout))
        except Exception:
            return False

    def _overlay_is_running(self) -> bool:
        return self._overlay_ping(0.15)

    def _ensure_overlay(self, timeout: float | None = None) -> bool:
        """Ensure overlay process is running (auto-start once, no duplicates)."""
        if self._overlay_client is not None:
            return True
        if self._overlay_ping(0.12):
            self._update_status(overlay="running")
            return True
        if not self._overlay_autostart:
            self._update_status(overlay="stopped")
            return False
        with self._overlay_lock:
            if self._overlay_ping(0.12):
                self._update_status(overlay="running")
                return True
            proc = self._overlay_proc
            if proc is None or (hasattr(proc, "poll") and proc.poll() is not None):
                env = dict(os.environ)
                src = str(self.repo_root / "src")
                current = env.get("PYTHONPATH", "")
                env["PYTHONPATH"] = src + ((":" + current) if current else "")
                try:
                    proc = subprocess.Popen(
                        [sys.executable, "-m", "qviendo", "overlay"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                        cwd=str(self.repo_root),
                        env=env,
                    )
                except Exception:
                    self._overlay_proc = None
                    self._update_status(overlay="stopped")
                    return False
                self._overlay_proc = proc
                self._panel_open = False
            wait_s = self._overlay_start_timeout if timeout is None else float(timeout)
            deadline = time.monotonic() + max(0.1, wait_s)
            while time.monotonic() < deadline:
                if self._overlay_ping(0.15):
                    self._update_status(overlay="running")
                    return True
                if proc is not None and hasattr(proc, "poll") and proc.poll() is not None:
                    break
                time.sleep(0.05)
            self._update_status(overlay="stopped")
            return False

    def _stop_overlay_process(self) -> None:
        with self._overlay_lock:
            proc, self._overlay_proc = self._overlay_proc, None
        if proc is None:
            return
        try:
            if hasattr(proc, "poll") and proc.poll() is not None:
                return
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
            return
        except Exception:
            pass
        try:
            proc.kill()
            proc.wait(timeout=1.0)
        except Exception:
            pass

    def _toggle_text_panel(self) -> str:
        client = self._overlay_client
        if client is None:
            try:
                client = self._overlay_client_or_default()
            except Exception:
                client = None
        if self._panel_open:
            self._panel_open = False
            fn = getattr(client, "hide_panel", None) if client is not None else None
            if callable(fn):
                try:
                    fn(timeout=0.5)
                except Exception:
                    pass
            return "hidden"
        self._panel_open = True
        fn = getattr(client, "show_panel", None) if client is not None else None
        if callable(fn):
            try:
                fn(timeout=0.5)
            except Exception:
                pass
        return "shown"

    # --- voice capture / STT ---
    def _voice_active(self) -> bool:
        with self._voice_lock:
            job = self._voice_job
            return job is not None and not job.cancelled

    def _voice_is_current(self, job: _VoiceJob) -> bool:
        with self._voice_lock:
            return (
                self._voice_job is job
                and not job.cancelled
                and not job.cancel_event.is_set()
            )

    def _make_recorder(self):
        if self._recorder_factory is not None:
            return self._recorder_factory()
        return AudioRecorder(
            max_seconds=self.voice_max_seconds,
            no_voice_seconds=self.voice_no_voice_seconds,
            silence_seconds=self.voice_silence_seconds,
        )

    def _get_stt(self):
        if self._stt is not None:
            return self._stt
        if self._stt_factory is not None:
            self._stt = self._stt_factory()
        else:
            self._stt = get_stt()
        return self._stt

    def _push_overlay_voice(self, **extra) -> None:
        client = self._overlay_client
        if client is None:
            try:
                client = self._overlay_client_or_default()
            except Exception:
                client = None
        if client is None or not hasattr(client, "state"):
            return
        payload = {
            "mode": self.status.mode,
            "listening": bool(self.status.listening),
            "transcribing": bool(self.status.transcribing),
            "transcript": self.status.transcript or "",
            "state": self.status.state,
        }
        payload.update(extra)
        try:
            client.state(timeout=0.2, **payload)
        except Exception:
            pass

    def _cancel_voice(self, reason: str = "cancel") -> bool:
        """Invalidate the current voice job and return immediately (no join)."""
        with self._voice_lock:
            job = self._voice_job
            if job is None or job.cancelled:
                return False
            job.cancelled = True
            job.cancel_event.set()
            job.stop_event.set()
            self._voice_job = None
            self._voice_state = "idle"
            rec = job.recorder
        if rec is not None:
            try:
                rec.cancel()
            except Exception:
                pass
        fields = {
            "listening": False,
            "transcribing": False,
            "last_error": f"voice: {reason}",
        }
        if self.status.state in ("LISTENING", "TRANSCRIBING"):
            fields["state"] = "IDLE"
        self._update_status(**fields)
        self._push_overlay_voice()
        return True

    def _dismiss_paused_session_for_voice(self, timeout: float = 0.5) -> bool:
        """Stop a PAUSED_HUMAN/PAUSED session so a new voice order can start."""
        if self.status.state not in ("PAUSED_HUMAN", "PAUSED"):
            return False
        self._abort_session("voice_new_order")
        deadline = time.monotonic() + max(0.05, float(timeout))
        while time.monotonic() < deadline:
            self._cleanup_finished_session()
            with self._lock:
                sess = self._session
                t = self._session_thread
            if sess is None or t is None or not t.is_alive():
                break
            time.sleep(0.02)
        return True

    def _voice_toggle(self) -> dict:
        with self._voice_lock:
            job = self._voice_job
            vstate = self._voice_state
        if job is not None and not job.cancelled:
            if vstate == "listening":
                job.stop_event.set()
                return {"ok": True, "voice": "stop_requested", "listening": True}
            if vstate == "transcribing":
                # New PTT while a previous transcription is still running:
                # invalidate old generation (non-blocking) and start fresh.
                self._cancel_voice("new_toggle")
        # PAUSED_HUMAN/PAUSED session: cancel old order and start new listen
        if self.status.state in ("PAUSED_HUMAN", "PAUSED"):
            self._dismiss_paused_session_for_voice()
        # reject while an action session is active
        self._cleanup_finished_session()
        with self._lock:
            sess = self._session
            t = self._session_thread
        if sess is not None and t is not None and t.is_alive():
            return {"ok": False, "error": "session already running", "voice": "idle"}
        with self._voice_lock:
            self._voice_seq += 1
            job_id = self._voice_seq
            self._voice_state = "starting"
        try:
            recorder = self._make_recorder()
            recorder.start()
        except Exception as exc:  # noqa: BLE001
            with self._voice_lock:
                self._voice_state = "idle"
            msg = str(exc)[:160] if isinstance(exc, (AudioError, STTError)) else type(exc).__name__
            self._update_status(
                listening=False,
                transcribing=False,
                last_error=f"voice: {msg}",
            )
            self._push_overlay_voice()
            return {"ok": False, "error": msg, "voice": "idle"}
        job = _VoiceJob(id=job_id, recorder=recorder)
        with self._voice_lock:
            self._voice_job = job
            self._voice_state = "listening"
        self._update_status(
            state="LISTENING",
            mode="voice",
            listening=True,
            transcribing=False,
            transcript=None,
            last_error=None,
        )
        self._push_overlay_voice()
        th = threading.Thread(
            target=self._voice_worker, args=(job,), name=f"qviendo-voice-{job_id}", daemon=True
        )
        job.thread = th
        th.start()
        return {"ok": True, "voice": "listening", "listening": True}

    def _voice_worker(self, job: _VoiceJob) -> None:
        recorder = job.recorder
        stopped_ok = False
        try:
            while True:
                if not self._voice_is_current(job):
                    return
                if job.stop_event.is_set():
                    break
                if recorder.wait(0.05):
                    break
            if not self._voice_is_current(job):
                return
            wav = recorder.stop()
            stopped_ok = True
            if not self._voice_is_current(job):
                return
            with self._voice_lock:
                if self._voice_job is not job:
                    return
                self._voice_state = "transcribing"
            self._update_status(
                state="TRANSCRIBING",
                listening=False,
                transcribing=True,
                transcript=None,
                last_error=None,
            )
            self._push_overlay_voice()
            stt = self._get_stt()
            text = stt.transcribe(
                wav,
                language=self.voice_language,
                cancel_event=job.cancel_event,
            )
            wav = b""
            # Critical: discard results from cancelled/obsolete generations.
            if not self._voice_is_current(job):
                return
            text = (text or "").strip()
            with self._voice_lock:
                if self._voice_job is not job or job.cancelled or job.cancel_event.is_set():
                    return
                self._voice_state = "launching"
            self._update_status(
                state="IDLE",
                listening=False,
                transcribing=False,
                transcript=text[:2000] or None,
                last_error=None if text else "voice: transcripción vacía",
            )
            self._push_overlay_voice()
            if text:
                # Hold _voice_lock across the final check + _start_session so a
                # concurrent stop/cancel cannot invalidate between them; cancel's
                # _abort_session stops any just-started session afterwards.
                with self._voice_lock:
                    if (
                        self._voice_job is not job
                        or job.cancelled
                        or job.cancel_event.is_set()
                    ):
                        return
                    reply = self._start_session(
                        text,
                        mode="drive",
                        capture_mode=default_capture_mode(),
                    )
                if not self._voice_is_current(job):
                    # A cancel raced after session creation: stop handler also
                    # calls _abort_session; don't touch status/last_error.
                    pass
                elif not reply.get("ok"):
                    self._update_status(
                        last_error=f"voice: {str(reply.get('error', 'do failed'))[:160]}"
                    )
                    self._push_overlay_voice()
        except Exception as exc:  # noqa: BLE001
            if not self._voice_is_current(job):
                return
            if isinstance(exc, (AudioError, STTError)):
                msg = str(exc)[:160]
            else:
                msg = type(exc).__name__
            self._update_status(
                state="IDLE",
                listening=False,
                transcribing=False,
                last_error=f"voice: {msg}",
            )
            self._push_overlay_voice()
        finally:
            if not stopped_ok:
                try:
                    recorder.cancel()
                except Exception:
                    pass
            with self._voice_lock:
                if self._voice_job is job:
                    self._voice_job = None
                    self._voice_state = "idle"

    # --- status / state callbacks ---
    def _update_status(self, **fields) -> None:
        with self._status_lock:
            for k, v in fields.items():
                if hasattr(self.status, k):
                    setattr(self.status, k, v)
            self.status.updated_at = time.time()

    def _on_session_state(self, state: str, info: dict) -> None:
        self._update_status(
            state=state,
            session_id=info.get("session_id"),
            active_model=info.get("active_model"),
            last_error=info.get("last_error"),
            reason=info.get("reason"),
            actions=int(info.get("actions", 0) or 0),
            model_calls=int(info.get("model_calls", 0) or 0),
            run_mode=info.get("run_mode") or self.status.run_mode,
            capture_mode=info.get("capture_mode") or self.status.capture_mode,
        )

    def _status_snapshot(self) -> dict:
        with self._status_lock:
            data = self.status.to_dict()
        with self._lock:
            pending = self._pending_confirm
            if pending is not None and not pending.event.is_set():
                data["pending_confirm"] = {
                    "action_type": pending.action_type,
                    "question": pending.question,
                    "reason": pending.reason,
                }
            else:
                data["pending_confirm"] = None
        return data

    # --- confirmation hook (overlay modal in v1b uses the same callback) ---
    def _confirm_cb(
        self,
        action: dict,
        *,
        question: str | None = None,
        reason: str = "",
        context: dict | None = None,
        timeout: float | None = None,
        cancel_event=None,
    ) -> bool:
        try:
            self._ensure_overlay()
        except Exception:
            pass
        pending = PendingConfirm(
            question=question,
            reason=reason,
            action_type=action.get("type") if isinstance(action, dict) else None,
        )
        with self._lock:
            self._pending_confirm = pending
        waittime = float(timeout) if timeout is not None else 30.0
        deadline = time.monotonic() + max(0.0, waittime)
        try:
            # Prefer the overlay modal when the overlay is alive; otherwise keep
            # the control-socket `confirm approve|deny` fallback.
            overlay = self._overlay_client_or_default()
            used_overlay = False
            if hasattr(overlay, "request_confirm"):
                try:
                    if overlay.ping(timeout=0.12):
                        used_overlay = True
                        cid = f"c_{int(time.time() * 1000)}_{os.getpid()}"
                        with self._lock:
                            if self._pending_confirm is pending:
                                pending.overlay_modal_active = True
                        try:
                            decision = overlay.request_confirm(
                                cid,
                                question,
                                reason,
                                action if isinstance(action, dict) else {},
                                timeout=max(0.0, deadline - time.monotonic()),
                                cancel_event=cancel_event,
                            )
                        finally:
                            pending.overlay_modal_active = False
                        pending.approved = decision == "approve"
                        return bool(pending.approved)
                except Exception:
                    if used_overlay:
                        # Overlay was selected but the modal connection failed;
                        # fail closed for safety instead of silently approving.
                        pending.approved = False
                        return False
            while not pending.event.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    pending.approved = False
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    pending.approved = False
                    break
                pending.event.wait(min(0.05, remaining))
        finally:
            with self._lock:
                if self._pending_confirm is pending:
                    self._pending_confirm = None
        return bool(pending.approved)

    def resolve_confirm(self, approve: bool) -> bool:
        with self._lock:
            pending = self._pending_confirm
            if pending is None or pending.event.is_set():
                return False
            pending.approved = bool(approve)
            pending.event.set()
            return True

    def _cancel_pending_confirm(self) -> None:
        with self._lock:
            pending = self._pending_confirm
            if pending is not None and not pending.event.is_set():
                pending.approved = False
                pending.event.set()

    # --- default session wiring ---
    def _default_session(
        self, instruction: str, mode: str = "drive", capture_mode: str = "output"
    ):
        from .brain.opencode import OpenCodeBrain
        from .executor import CulExecutor
        from .overlay import OverlayClient
        from .session import SessionController, SessionLimits, SessionLog

        if self._brain is None:
            self._brain = OpenCodeBrain(repo_root=self.repo_root)
        executor = CulExecutor()
        limits = self.session_limits or SessionLimits()
        return SessionController(
            instruction,
            brain=self._brain,
            executor=executor,
            confirm_cb=self._confirm_cb,
            overlay_client=OverlayClient(overlay_socket_path(), timeout=1.0),
            logger=SessionLog(),
            limits=limits,
            on_state=self._on_session_state,
            mode=mode,
            capture_mode=capture_mode,
        )

    # --- human input monitor ---
    def _start_human_input(self) -> None:
        if not self.enable_human_input:
            self._human_input_ok = False
            self._human_input_reason = "human input monitor disabled"
            self._update_status(human_input="disabled")
            return
        from .human_input import HumanInputMonitor, evdev_status

        mod = evdev_status()
        if not mod.get("available"):
            self._human_input_ok = False
            self._human_input_reason = "evdev module unavailable"
            self._update_status(human_input="unavailable")
            print(
                "# qviendo: monitor de input humano no disponible (evdev ausente); sesiones bloqueadas salvo --allow-no-evdev.",
                file=sys.stderr,
            )
            return
        mon = HumanInputMonitor(
            on_activity=self._on_human_activity,
            on_double_esc=self._on_double_esc,
        )
        try:
            mon.open_devices()
            devices = len(getattr(mon, "_devices", {}) or {})
        except Exception as exc:  # noqa: BLE001
            mon.close()
            self._human_input_ok = False
            self._human_input_reason = f"evdev init failed: {type(exc).__name__}"
            self._update_status(human_input="unavailable")
            print(
                f"# qviendo: monitor de input humano falló ({type(exc).__name__}); sesiones bloqueadas salvo --allow-no-evdev.",
                file=sys.stderr,
            )
            return
        if devices <= 0:
            mon.close()
            self._human_input_ok = False
            self._human_input_reason = "no readable physical evdev devices"
            self._update_status(human_input="unavailable")
            print(
                "# qviendo: sin permisos/dispositivos físicos de evdev; sesiones bloqueadas salvo --allow-no-evdev.",
                file=sys.stderr,
            )
            return
        self._human_monitor = mon
        self._human_input_ok = True
        self._human_input_reason = None
        self._update_status(human_input="active")
        t = threading.Thread(target=self._human_loop, name="qviendo-human-input", daemon=True)
        self._human_thread = t
        t.start()

    def _human_loop(self) -> None:
        mon = self._human_monitor
        if mon is None:
            return
        try:
            while not self._stop_event.is_set():
                mon.poll_once(timeout=0.2)
        except Exception as exc:  # noqa: BLE001
            self._human_input_ok = False
            self._human_input_reason = f"evdev monitor stopped: {type(exc).__name__}"
            self._update_status(human_input="unavailable")
            print(
                f"# qviendo: monitor de input humano terminó por error ({type(exc).__name__}); "
                "sesiones bloqueadas salvo --allow-no-evdev.",
                file=sys.stderr,
            )
        finally:
            try:
                mon.close()
            except Exception:
                pass
            if not self._stop_event.is_set() and self._human_input_ok:
                # Loop exited unexpectedly without exception: still fail closed.
                self._human_input_ok = False
                self._human_input_reason = "evdev monitor stopped"
                self._update_status(human_input="unavailable")

    def _on_human_activity(self, activity) -> None:
        with self._lock:
            sess = self._session
        if sess is not None and hasattr(sess, "notify_human_activity"):
            try:
                sess.notify_human_activity(getattr(activity, "kind", ""))
            except Exception:
                pass

    def _on_double_esc(self) -> None:
        with self._lock:
            sess = self._session
        if sess is not None and hasattr(sess, "notify_double_esc"):
            try:
                sess.notify_double_esc()
            except Exception:
                pass
        else:
            self._abort_session("double_esc")

    # --- session lifecycle ---
    def _cleanup_finished_session(self) -> None:
        with self._lock:
            sess = self._session
            t = self._session_thread
        if sess is None:
            return
        if t is not None and t.is_alive():
            return
        try:
            r = sess.is_running() if hasattr(sess, "is_running") else False
        except Exception:
            r = False
        if r:
            return
        executor = getattr(sess, "executor", None)
        if executor is not None and hasattr(executor, "close"):
            try:
                executor.close()
            except Exception:
                pass
        with self._lock:
            if self._session is sess:
                self._session = None
                self._session_thread = None

    def _abort_session(self, reason: str) -> bool:
        self._cancel_voice(reason)
        with self._lock:
            sess = self._session
        self._cancel_pending_confirm()
        if sess is None:
            return False
        try:
            if hasattr(sess, "is_running") and not sess.is_running():
                return False
        except Exception:
            pass
        try:
            if hasattr(sess, "stop"):
                sess.stop(reason)
            return True
        except Exception:
            return False

    def _run_session_thread(self, sess) -> None:
        try:
            if hasattr(sess, "start"):
                sess.start()
                t = getattr(sess, "_thread", None)
                if t is not None and t is not threading.current_thread():
                    t.join()
            elif hasattr(sess, "run"):
                sess.run()
        finally:
            try:
                self._cleanup_finished_session_for(sess)
            except Exception:
                pass

    def _cleanup_finished_session_for(self, sess) -> None:
        executor = getattr(sess, "executor", None)
        if executor is not None and hasattr(executor, "close"):
            try:
                executor.close()
            except Exception:
                pass
        with self._lock:
            if self._session is sess:
                self._session = None
                self._session_thread = None

    def _start_session(
        self, instruction: str, mode: str = "drive", capture_mode: str = "output"
    ) -> dict:
        if mode not in SESSION_MODES:
            return {"ok": False, "error": f"invalid mode {mode!r} (drive|dry-run|guide)"}
        if capture_mode not in CAPTURE_MODES:
            return {"ok": False, "error": f"invalid capture_mode {capture_mode!r} (output|window)"}
        self._cleanup_finished_session()
        with self._lock:
            sess = self._session
            t = self._session_thread
        if sess is not None and (t is not None and t.is_alive()):
            snap = self._status_snapshot()
            return {
                "ok": False,
                "error": "session already running",
                "state": snap.get("state"),
                "session_id": snap.get("session_id"),
                "hint": "usar `qviendo stop` o `qviendo resume`/`confirm` según el estado",
            }
        try:
            if self.session_factory is not None:
                try:
                    sess = self.session_factory(
                        instruction, self, mode=mode, capture_mode=capture_mode
                    )
                except TypeError:
                    sess = self.session_factory(instruction, self)
            else:
                sess = self._default_session(
                    instruction, mode=mode, capture_mode=capture_mode
                )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"cannot create session: {type(exc).__name__}: {str(exc)[:200]}"}
        sid = getattr(sess, "session_id", None)
        self._update_status(
            state="STARTING",
            session_id=sid,
            reason=None,
            last_error=None,
            actions=0,
            model_calls=0,
            run_mode=mode,
            capture_mode=capture_mode,
        )
        t = threading.Thread(target=self._run_session_thread, args=(sess,), name="qviendo-session", daemon=True)
        with self._lock:
            self._session = sess
            self._session_thread = t
        t.start()
        return {"ok": True, "accepted": True, "session_id": sid, "state": "STARTING"}

    # --- control request handling ---
    def handle_request(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd == "status":
            self._cleanup_finished_session()
            self._update_status(overlay="running" if self._overlay_is_running() else "stopped")
            snap = self._status_snapshot()
            return {
                "ok": True,
                "daemon": "running",
                "human_input_ok": self._human_input_ok,
                "human_input_reason": self._human_input_reason,
                "allow_no_evdev": self.allow_no_evdev,
                **snap,
            }
        if cmd == "do":
            instruction = req.get("instruction")
            if instruction is None:
                instruction = req.get("text")
            if not isinstance(instruction, str) or not instruction.strip():
                return {"ok": False, "error": "instruction must be a non-empty string"}
            if len(instruction) > 4000:
                return {"ok": False, "error": "instruction too long (max 4000 chars)"}
            if not self._human_input_ok and not self.allow_no_evdev:
                return {
                    "ok": False,
                    "daemon": "running",
                    "error": (
                        "human input monitor unavailable: sesiones deshabilitadas por defecto "
                        "(usar --allow-no-evdev solo en modo test; ver README)"
                    ),
                    "error_code": "human_input_unavailable",
                    "human_input": self.status.human_input,
                    "human_input_reason": self._human_input_reason,
                }
            mode = req.get("mode", "drive")
            if mode is None:
                mode = "drive"
            capture_mode = req.get("capture_mode", "output")
            if capture_mode is None:
                capture_mode = "output"
            if not isinstance(mode, str) or mode not in SESSION_MODES:
                return {
                    "ok": False,
                    "daemon": "running",
                    "error": f"mode must be one of {'|'.join(SESSION_MODES)}",
                }
            if not isinstance(capture_mode, str) or capture_mode not in CAPTURE_MODES:
                return {
                    "ok": False,
                    "daemon": "running",
                    "error": f"capture_mode must be one of {'|'.join(CAPTURE_MODES)}",
                }
            try:
                self._ensure_overlay()
            except Exception:
                pass
            reply = self._start_session(
                instruction.strip(), mode=mode, capture_mode=capture_mode
            )
            reply.setdefault("daemon", "running")
            reply.setdefault("mode", mode)
            reply.setdefault("capture_mode", capture_mode)
            return reply
        if cmd == "stop":
            voice_cancelled = self._cancel_voice("control_stop")
            stopped = self._abort_session("control_stop")
            snap = self._status_snapshot()
            return {
                "ok": True,
                "daemon": "running",
                "stopped": stopped,
                "voice_cancelled": bool(voice_cancelled),
                **snap,
            }
        if cmd == "confirm":
            with self._lock:
                pending_now = self._pending_confirm
                modal_active = bool(
                    pending_now is not None
                    and not pending_now.event.is_set()
                    and pending_now.overlay_modal_active
                )
            if modal_active:
                snap = self._status_snapshot()
                return {
                    "ok": False,
                    "daemon": "running",
                    "error": "overlay modal active: responder en el modal del overlay",
                    "error_code": "overlay_modal_active",
                    "resolved": False,
                    **snap,
                }
            raw = req.get("decision", req.get("approve"))
            if isinstance(raw, str):
                approve = raw.strip().lower() in ("approve", "approved", "yes", "y", "true", "1", "allow")
            else:
                approve = bool(raw)
            found = self.resolve_confirm(approve)
            snap = self._status_snapshot()
            return {"ok": True, "daemon": "running", "resolved": found, "approved": approve, **snap}
        if cmd == "resume":
            with self._lock:
                sess = self._session
            ok = False
            if sess is not None and hasattr(sess, "resume"):
                try:
                    ok = bool(sess.resume())
                except Exception:
                    ok = False
            snap = self._status_snapshot()
            return {"ok": True, "daemon": "running", "resumed": ok, **snap}
        if cmd == "hotkey":
            arg = req.get("arg")
            if arg not in ("toggle", "mode"):
                return {"ok": False, "daemon": "running", "error": "hotkey arg must be toggle|mode"}
            try:
                self._ensure_overlay()
            except Exception:
                pass
            panel_state = None
            if arg == "mode":
                if self._voice_active():
                    self._cancel_voice("mode_toggle")
                new_mode = "voice" if self.status.mode == "text" else "text"
                self._update_status(mode=new_mode)
                save_voice_mode(new_mode)
                if self.status.state in ("LISTENING", "TRANSCRIBING"):
                    self._update_status(state="IDLE")
                self._push_overlay_voice()
            elif arg == "toggle":
                if self.status.mode == "voice":
                    result = self._voice_toggle()
                    snap = self._status_snapshot()
                    out = {"ok": bool(result.get("ok")), "daemon": "running", "hotkey": arg, **snap}
                    out["voice"] = result.get("voice")
                    if result.get("error"):
                        out["error"] = result.get("error")
                    return out
                with self._lock:
                    sess = self._session
                resumed = False
                if sess is not None and hasattr(sess, "resume"):
                    try:
                        resumed = bool(sess.resume())
                    except Exception:
                        resumed = False
                if not resumed:
                    panel_state = self._toggle_text_panel()
                    self._update_status(state="IDLE")
            snap = self._status_snapshot()
            out = {"ok": True, "daemon": "running", "hotkey": arg, **snap}
            if panel_state is not None:
                out["panel"] = panel_state
            return out
        return {"ok": False, "daemon": "running", "error": f"unknown cmd {cmd!r}"}

    # --- socket loop ---
    def _bind(self) -> socket.socket:
        default_sock = control_socket_path()
        if self.sock_path == default_sock:
            # Only create/chmod our own qviendo runtime subdir, never arbitrary dirs.
            ensure_runtime_dir()
        else:
            self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        if self.sock_path.exists():
            if self.is_running():
                raise ControlUnavailable(f"daemon already listening at {self.sock_path}")
            try:
                self.sock_path.unlink()
            except OSError:
                pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.sock_path))
        try:
            os.chmod(self.sock_path, 0o600)
        except OSError:
            pass
        srv.listen(16)
        srv.setblocking(False)
        self._server_sock = srv
        return srv

    def serve_forever(self) -> int:
        srv = self._bind()
        self._start_human_input()
        try:
            self._ensure_overlay()
        except Exception:
            pass
        sel = selectors.DefaultSelector()
        sel.register(srv, selectors.EVENT_READ)
        old_int = signal.getsignal(signal.SIGINT)
        old_term = signal.getsignal(signal.SIGTERM)

        def handle_signal(_signum, _frame):
            # Signal handler only sets flags/events (no locks): processed in loop.
            self._pending_abort_reason = "signal"
            self._stop_event.set()

        try:
            signal.signal(signal.SIGINT, handle_signal)
            signal.signal(signal.SIGTERM, handle_signal)
        except Exception:
            pass
        try:
            while True:
                if self._pending_abort_reason:
                    reason = self._pending_abort_reason
                    self._pending_abort_reason = None
                    self._abort_session(reason)
                if self._stop_event.is_set():
                    break
                events = sel.select(timeout=0.05)
                for _key, _mask in events:
                    try:
                        conn, _ = srv.accept()
                    except OSError:
                        continue
                    with conn:
                        try:
                            conn.settimeout(1.0)
                            data = b""
                            while b"\n" not in data and len(data) < 65536:
                                part = conn.recv(4096)
                                if not part:
                                    break
                                data += part
                            line = data.split(b"\n", 1)[0].decode("utf-8", "replace").strip()
                            req = json.loads(line) if line else {}
                            if not isinstance(req, dict):
                                req = {}
                        except Exception:
                            req = {}
                        try:
                            reply = self.handle_request(req)
                        except Exception as exc:  # noqa: BLE001
                            reply = {"ok": False, "daemon": "running", "error": f"internal error: {type(exc).__name__}"}
                        try:
                            conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                        except OSError:
                            pass
            # stop any active session on clean shutdown
            self._abort_session("shutdown")
            with self._lock:
                sess = self._session
                t = self._session_thread
            if t is not None and t.is_alive():
                t.join(timeout=1.0)
            if sess is not None:
                self._cleanup_finished_session_for(sess)
        finally:
            sel.close()
            try:
                srv.close()
            except OSError:
                pass
            try:
                self.sock_path.unlink()
            except OSError:
                pass
            try:
                signal.signal(signal.SIGINT, old_int)
                signal.signal(signal.SIGTERM, old_term)
            except Exception:
                pass
            if self._brain is not None:
                server = getattr(self._brain, "server", None)
                if server is not None and hasattr(server, "stop"):
                    try:
                        server.stop()
                    except Exception:
                        pass
            try:
                self._stop_overlay_process()
            except Exception:
                pass
        return 0

    def stop(self) -> None:
        self._stop_event.set()
        self._abort_session("daemon_stop")
        try:
            self._stop_overlay_process()
        except Exception:
            pass


# --- lock helper for `daemon --ensure` ---
def _lock_path() -> Path:
    return runtime_dir() / "daemon.lock"


def acquire_daemon_lock(blocking: bool = False):
    ensure_runtime_dir()
    fd = os.open(str(_lock_path()), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.chmod(_lock_path(), 0o600)
    except OSError:
        pass
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
    except BlockingIOError:
        os.close(fd)
        return None
    try:
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
    except OSError:
        pass
    return fd


def run_daemon(ensure: bool = False, **daemon_kwargs) -> int:
    if ensure and is_running():
        return 0
    if not ensure and is_running():
        return 1
    lock_fd = acquire_daemon_lock(blocking=False)
    if lock_fd is None:
        return 0 if ensure else 1
    try:
        if ensure and is_running():
            return 0
        daemon = Daemon(**daemon_kwargs)
        return daemon.serve_forever()
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except Exception:
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass


__all__ = [
    "Daemon",
    "PendingConfirm",
    "acquire_daemon_lock",
    "is_running",
    "run_daemon",
]

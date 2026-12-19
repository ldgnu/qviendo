"""Text session state machine for qviendo v1a.

State machine:
  IDLE -> STARTING -> OBSERVING -> THINKING ->
      (WAITING_CONFIRM | EXECUTING) -> OBSERVING -> ... ->
      DONE | ABORTED | PAUSED_HUMAN | PAUSED

Design notes:
* Capture uses ``capture.py`` with the overlay hide/ACK/show handshake when the
  overlay socket answers ping; otherwise direct grim capture. Tests inject
  ``capture_fn``.
* Brain is invoked single-flight (the adapter enforces single-flight too); the
  session re-validates every envelope with ``actions.validate_envelope``.
* Policy runs per action via ``policy.decide``. ``confirm`` calls
  ``confirm_cb(action, question=..., reason=..., context=...) -> bool`` and
  enters WAITING_CONFIRM. In v1b the overlay modal calls the same callback
  (blocking until approve/deny/timeout) and resolves it; the daemon exposes a
  ``confirm`` control command for the CLI fallback.
* Human pause: call ``notify_human_activity()`` during THINKING/EXECUTING; the
  in-flight brain request is cancelled and the loop waits in PAUSED_HUMAN until
  ``resume()`` or ``stop()``. Double Esc calls ``stop("double_esc")``.
* Logging: only metadata events to ``$XDG_STATE_HOME/qviendo/sessions.jsonl``;
  never instruction text, screen text, window titles, typed text, or
  coordinates.
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .actions import ActionValidationError, validate_envelope
from .brain.base import BrainProtocolError
from .capture import CapturedFrame, capture_frame
from .compositor import window_context as _compositor_window_context
from .config import CAPTURE_MODES, SESSION_MODES, overlay_socket_path, state_dir
from .overlay import OverlayClient
from .policy import decide as policy_decide
from .state import SessionState


class SessionStopped(RuntimeError):
    pass


class SessionPaused(RuntimeError):
    pass


@dataclass
class SessionLimits:
    max_duration_s: float = 600.0
    max_actions: int = 120
    max_model_calls: int = 60
    max_actions_per_turn: int = 3
    no_progress_s: float = 30.0
    max_consecutive_errors: int = 3
    loop_repeats: int = 2
    confirm_timeout_s: float = 30.0


class SessionLog:
    """Append-only metadata-only JSONL log (0600, parent 0700)."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else state_dir() / "sessions.jsonl"
        self._lock = threading.Lock()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.parent.chmod(0o700)
        except OSError:
            pass

    def write(self, event: dict) -> None:
        record = {"ts": time.time(), **event}
        line = json.dumps(record, ensure_ascii=False, sort_keys=True)
        with self._lock:
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                try:
                    os.write(fd, (line + "\n").encode("utf-8"))
                finally:
                    os.close(fd)
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
            except OSError:
                pass


def focused_window_context(timeout: float = 1.0) -> dict:
    """Return focused window/output metadata from the active compositor.

    Sources (in order): ``qwertywmctl get state`` (qwertywm/River),
    ``swaymsg -t get_tree`` (Sway), CUL MCP ``focused_window``. Best effort:
    returns ``{}`` when nothing is available (see ``compositor.probe``).
    """
    return _compositor_window_context(timeout=timeout)

def _default_capture(seq: int, capture_mode: str = "output") -> CapturedFrame:
    client = OverlayClient(overlay_socket_path(), timeout=1.0)
    has_overlay = False
    try:
        has_overlay = client.ping(timeout=0.15)
    except Exception:
        has_overlay = False
    # Capture only the focused window's output (qwertywmctl get state) so
    # frame coordinates map 1:1 to that output + its global offset.
    window_ctx = focused_window_context(timeout=1.0)
    return capture_frame(
        overlay_socket=client.socket_path,
        require_overlay=has_overlay,
        seq=seq,
        window_context=window_ctx,
        capture_mode=capture_mode,
    )


class SessionController:
    def __init__(
        self,
        instruction: str,
        *,
        brain,
        executor,
        capture_fn: Callable[[int], CapturedFrame] | None = None,
        window_context_fn: Callable[[], dict] | None = None,
        confirm_cb: Callable[..., bool] | None = None,
        overlay_client: OverlayClient | None = None,
        logger: SessionLog | None = None,
        limits: SessionLimits | None = None,
        session_id: str | None = None,
        on_state: Callable[[str, dict], None] | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        pass_context_extra: dict | None = None,
        mode: str = "drive",
        capture_mode: str = "output",
    ) -> None:
        if mode not in SESSION_MODES:
            raise ValueError(f"invalid session mode: {mode!r} (expected drive|dry-run|guide)")
        if capture_mode not in CAPTURE_MODES:
            capture_mode = "output"
        self.instruction = instruction
        self.brain = brain
        self.executor = executor
        self.mode = mode
        self.capture_mode = capture_mode
        self.capture_fn = capture_fn or (
            lambda seq: _default_capture(seq, capture_mode=self.capture_mode)
        )
        self.window_context_fn = window_context_fn or focused_window_context
        self.confirm_cb = confirm_cb
        self.overlay_client = overlay_client
        self.logger = logger or SessionLog()
        self.limits = limits or SessionLimits()
        self.session_id = session_id or ("ses_" + uuid.uuid4().hex[:16])
        self.on_state = on_state
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep
        self.pass_context_extra = dict(pass_context_extra or {})

        self.state: SessionState = SessionState.IDLE
        self.reason: str | None = None
        self.abort_event = threading.Event()
        self.resume_event = threading.Event()
        self._cancel_current = threading.Event()
        self._confirm_cancel = threading.Event()
        self._pause_requested = threading.Event()
        self._state_lock = threading.Lock()
        self._running = False
        self._run_lock = threading.Lock()
        self._thread: threading.Thread | None = None

        self.actions_executed = 0
        self.model_calls = 0
        self.consecutive_errors = 0
        self.last_error: str | None = None
        self.last_actions: list[dict] = []
        self._seen_action_frame: dict[tuple[str, str], int] = {}
        self._last_frame: CapturedFrame | None = None
        self._seq = 0
        self._last_progress_at = self.clock()
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._current_frame: CapturedFrame | None = None
        self._say = ""

    # --- overlay bridge (best effort, never blocks the session) ---
    def _push_overlay_state(self, **extra) -> None:
        client = self.overlay_client
        if client is None:
            return
        payload = {
            "state": self.state.value,
            "reason": self.reason,
            "say": self._say,
            "active_model": getattr(self.brain, "active_model", None),
            "instruction": str(self.instruction or "")[:160],
            "actions": self.actions_executed,
            "model_calls": self.model_calls,
            "run_mode": self.mode,
            "capture_mode": self.capture_mode,
        }
        payload.update(extra)
        try:
            client.state(**payload, timeout=0.05)
        except TypeError:
            # Compat with test doubles / older clients that don't accept timeout.
            try:
                client.state(**payload)
            except Exception:
                pass
        except Exception:
            pass

    def _push_overlay_state_async(self, **extra) -> None:
        if self.overlay_client is None:
            return
        threading.Thread(
            target=lambda: self._push_overlay_state(**extra),
            name=f"qviendo-overlay-state-{self.session_id}",
            daemon=True,
        ).start()

    def _show_overlay_start(self) -> None:
        client = self.overlay_client
        if client is None:
            return
        if self.mode == "drive":
            try:
                client.clear(timeout=0.2)
            except Exception:
                pass
        try:
            client.show(timeout=0.3)
        except Exception:
            pass

    # --- status / state ---
    def _set_state(self, state: SessionState, *, reason: str | None = None) -> None:
        with self._state_lock:
            self.state = state
            if reason is not None:
                self.reason = reason
        info = {
            "session_id": self.session_id,
            "state": state.value,
            "reason": self.reason,
            "actions": self.actions_executed,
            "model_calls": self.model_calls,
            "active_model": getattr(self.brain, "active_model", None),
            "last_error": self.last_error,
            "run_mode": self.mode,
            "capture_mode": self.capture_mode,
        }
        try:
            self.logger.write({"event": "state", **info})
        except Exception:
            pass
        self._push_overlay_state()
        if self.on_state:
            try:
                self.on_state(state.value, info)
            except Exception:
                pass

    def status(self) -> dict:
        with self._state_lock:
            return {
                "session_id": self.session_id,
                "state": self.state.value,
                "reason": self.reason,
                "actions": self.actions_executed,
                "model_calls": self.model_calls,
                "active_model": getattr(self.brain, "active_model", None),
                "last_error": self.last_error,
                "consecutive_errors": self.consecutive_errors,
                "run_mode": self.mode,
                "capture_mode": self.capture_mode,
            }

    def is_running(self) -> bool:
        return self._running

    # --- public control ---
    def stop(self, reason: str = "stop") -> None:
        self.reason = reason
        self.abort_event.set()
        self._cancel_current.set()
        self._confirm_cancel.set()
        self.resume_event.set()
        try:
            if hasattr(self.brain, "cancel"):
                self.brain.cancel()
        except Exception:
            pass
        try:
            closer = getattr(self.executor, "abort", None) or getattr(self.executor, "close", None)
            if callable(closer):
                closer()
        except Exception:
            pass
        try:
            threading.Thread(
                target=self._hide_overlay_end,
                name=f"qviendo-hide-{self.session_id}",
                daemon=True,
            ).start()
        except Exception:
            pass
        with self._state_lock:
            if self.state not in (SessionState.DONE, SessionState.ABORTED):
                self.state = SessionState.ABORTED
                if not self.reason:
                    self.reason = reason
        self._push_overlay_state_async()
        if self.on_state:
            try:
                self.on_state(
                    SessionState.ABORTED.value,
                    {
                        "session_id": self.session_id,
                        "state": SessionState.ABORTED.value,
                        "reason": self.reason,
                        "actions": self.actions_executed,
                        "model_calls": self.model_calls,
                        "active_model": getattr(self.brain, "active_model", None),
                        "last_error": self.last_error,
                        "run_mode": self.mode,
                        "capture_mode": self.capture_mode,
                    },
                )
            except Exception:
                pass

    def resume(self) -> bool:
        if self.state != SessionState.PAUSED_HUMAN:
            return False
        self.resume_event.set()
        return True

    def notify_human_activity(self, source: str = "") -> bool:
        with self._state_lock:
            active = self.state in (SessionState.THINKING, SessionState.EXECUTING)
        if not active:
            return False
        self._pause_requested.set()
        self._cancel_current.set()
        try:
            if hasattr(self.brain, "cancel"):
                self.brain.cancel()
        except Exception:
            pass
        try:
            closer = getattr(self.executor, "abort", None) or getattr(self.executor, "close", None)
            if callable(closer):
                closer()
        except Exception:
            pass
        return True

    def notify_double_esc(self) -> None:
        self.stop("double_esc")

    # --- lifecycle ---
    def start(self) -> threading.Thread:
        if self._running:
            raise RuntimeError("session already running")
        t = threading.Thread(target=self.run, name=f"qviendo-{self.session_id}", daemon=True)
        self._thread = t
        t.start()
        return t

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def run(self) -> str:
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("session already running")
        self._running = True
        self._started_at = self.clock()
        self._last_progress_at = self._started_at
        try:
            if self.abort_event.is_set():
                self._finish(SessionState.ABORTED, self.reason or "aborted")
                return self.state.value
            self._show_overlay_start()
            self._set_state(SessionState.STARTING)
            self._set_state(SessionState.OBSERVING)
            final_state, final_reason = self._loop()
            self._finish(final_state, final_reason)
        except SessionStopped:
            self._finish(SessionState.ABORTED, self.reason or "stopped")
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"session: {type(exc).__name__}"
            self._log_error("session", type(exc).__name__)
            self._finish(SessionState.PAUSED, "internal_error")
        finally:
            self._running = False
            try:
                keep = (
                    self.mode in ("dry-run", "guide")
                    and self.state == SessionState.DONE
                )
                self._hide_overlay_end(keep_annotations=keep)
            except Exception:
                pass
            self._log_end()
            self._run_lock.release()
        return self.state.value

    def _finish(self, state: SessionState, reason: str | None) -> None:
        self._finished_at = self.clock()
        self._set_state(state, reason=reason)

    def _log_end(self) -> None:
        try:
            elapsed_ms = None
            if self._started_at is not None:
                elapsed_ms = int(max(0.0, self.clock() - self._started_at) * 1000)
            self.logger.write(
                {
                    "event": "end",
                    "session_id": self.session_id,
                    "state": self.state.value,
                    "reason": self.reason,
                    "actions": self.actions_executed,
                    "model_calls": self.model_calls,
                    "duration_ms": elapsed_ms,
                    "active_model": getattr(self.brain, "active_model", None),
                    "run_mode": self.mode,
                    "capture_mode": self.capture_mode,
                }
            )
        except Exception:
            pass

    def _log_error(self, where: str, code: str | None = None) -> None:
        try:
            self.logger.write(
                {
                    "event": "error",
                    "session_id": self.session_id,
                    "where": where,
                    "error_code": (code or "error")[:64],
                }
            )
        except Exception:
            pass

    def _record_model_calls(self, before_total) -> None:
        after_total = getattr(self.brain, "total_model_calls", None)
        if (
            isinstance(before_total, int)
            and isinstance(after_total, int)
            and after_total > before_total
        ):
            delta = after_total - before_total
        else:
            delta = max(1, int(getattr(self.brain, "last_num_attempts", 1) or 1))
        self.model_calls += delta

    # --- main loop ---
    def _loop(self) -> tuple[SessionState, str | None]:
        while True:
            if self.abort_event.is_set():
                return SessionState.ABORTED, self.reason or "stopped"
            if self.mode in ("dry-run", "guide") and self._seq >= 1:
                # Preview modes are single-turn: never recapture/loop on errors.
                return SessionState.ABORTED, self.mode.replace("-", "_") + "_failed"
            limit_hit = self._check_time_limits()
            if limit_hit is not None:
                return limit_hit
            if self._pause_requested.is_set():
                self._handle_pause()
                continue
            # OBSERVING
            self._set_state(SessionState.OBSERVING)
            try:
                self._seq += 1
                frame = self.capture_fn(self._seq)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"capture: {type(exc).__name__}"
                self.consecutive_errors += 1
                self._log_error("capture", type(exc).__name__)
                if self.consecutive_errors >= self.limits.max_consecutive_errors:
                    return SessionState.PAUSED, "consecutive_errors"
                continue
            self._current_frame = frame
            self._note_frame_progress(frame)
            if self.last_error is None or self.consecutive_errors == 0:
                pass
            if self._pause_requested.is_set():
                self._handle_pause()
                continue

            # THINKING
            self._set_state(SessionState.THINKING)
            if self.model_calls >= self.limits.max_model_calls:
                return SessionState.DONE, "limit_model_calls"
            self._cancel_current = threading.Event()
            request = self._build_brain_request(frame)
            before_total = getattr(self.brain, "total_model_calls", None)
            try:
                envelope = self._call_brain(request)
            except SessionStopped:
                self._record_model_calls(before_total)
                raise
            except SessionPaused:
                self._record_model_calls(before_total)
                self._handle_pause()
                continue
            except BrainProtocolError as exc:
                self._record_model_calls(before_total)
                if self.abort_event.is_set():
                    return SessionState.ABORTED, self.reason or "stopped"
                if self._pause_requested.is_set():
                    self._handle_pause()
                    continue
                self.consecutive_errors += 1
                self.last_error = "brain: BrainProtocolError"
                self._log_error("brain", "BrainProtocolError")
                try:
                    self.logger.write(
                        {
                            "event": "turn_error",
                            "session_id": self.session_id,
                            "where": "brain",
                            "error_type": "BrainProtocolError",
                        }
                    )
                except Exception:
                    pass
                return SessionState.PAUSED, "invalid_model_response"
            except Exception as exc:  # noqa: BLE001
                self._record_model_calls(before_total)
                if self.abort_event.is_set():
                    return SessionState.ABORTED, self.reason or "stopped"
                if self._pause_requested.is_set():
                    self._handle_pause()
                    continue
                self.consecutive_errors += 1
                self.last_error = f"brain: {type(exc).__name__}"
                self._log_error("brain", type(exc).__name__)
                try:
                    self.logger.write(
                        {
                            "event": "turn_error",
                            "session_id": self.session_id,
                            "where": "brain",
                            "error_type": type(exc).__name__,
                        }
                    )
                except Exception:
                    pass
                if self.consecutive_errors >= self.limits.max_consecutive_errors:
                    return SessionState.PAUSED, "consecutive_errors"
                continue
            if self.abort_event.is_set():
                self._record_model_calls(before_total)
                return SessionState.ABORTED, self.reason or "stopped"
            if self._pause_requested.is_set():
                self._record_model_calls(before_total)
                self._handle_pause()
                continue
            self._record_model_calls(before_total)
            try:
                env_valid = validate_envelope(
                    envelope,
                    frame_width=frame.width,
                    frame_height=frame.height,
                )
            except ActionValidationError as exc:
                self.consecutive_errors += 1
                self.last_error = "contract: ActionValidationError"
                self._log_error("contract", type(exc).__name__)
                if self.consecutive_errors >= self.limits.max_consecutive_errors:
                    return SessionState.PAUSED, "consecutive_errors"
                continue
            actions = env_valid.get("actions") or []
            if len(actions) > self.limits.max_actions_per_turn:
                return SessionState.PAUSED, "actions_per_turn_exceeded"
            # Note: consecutive_errors is NOT reset here; execution errors from
            # previous turns must keep accumulating until a successful action.
            self._say = str(env_valid.get("say") or "")
            self._log_turn(env_valid, frame)
            self._push_overlay_state()
            if self.mode in ("dry-run", "guide"):
                return self._handle_preview_actions(actions, frame)
            # Wait: if brain returned any actions, clear pause request already handled
            final = self._process_actions(actions, frame)
            if final is not None:
                return final

    def _check_time_limits(self) -> tuple[SessionState, str] | None:
        now = self.clock()
        if self._started_at is not None and (now - self._started_at) >= self.limits.max_duration_s:
            return SessionState.DONE, "limit_duration"
        if self.actions_executed >= self.limits.max_actions:
            return SessionState.DONE, "limit_actions"
        if self.model_calls >= self.limits.max_model_calls:
            return SessionState.DONE, "limit_model_calls"
        if (now - self._last_progress_at) >= self.limits.no_progress_s:
            return SessionState.DONE, "no_progress"
        return None

    def _note_frame_progress(self, frame: CapturedFrame) -> None:
        if self._last_frame is not None:
            if frame.sha256 != self._last_frame.sha256:
                self._last_progress_at = self.clock()
        self._last_frame = frame

    def _handle_pause(self) -> None:
        self._pause_requested.clear()
        self.resume_event.clear()
        self._set_state(SessionState.PAUSED_HUMAN, reason="human_activity")
        while not self.abort_event.is_set():
            if self.resume_event.wait(timeout=0.05):
                break
        if self.abort_event.is_set():
            raise SessionStopped("stopped while paused")
        self._cancel_current.clear()
        self._set_state(SessionState.OBSERVING)

    def _build_brain_request(self, frame: CapturedFrame):
        try:
            window = self.window_context_fn() or {}
        except Exception:
            window = {}
        state = {
            "instruction": self.instruction,
            "last_actions": self.last_actions[-20:],
            "focused_window": {
                "app_id": window.get("app_id"),
                "window_title": window.get("window_title"),
                "window_id": window.get("window_id"),
                "workspace": window.get("workspace"),
                "monitor": window.get("monitor"),
                "geometry": window.get("geometry"),
                "output": window.get("output"),
                "multiple_screens": window.get("multiple_screens"),
                "screen_count": window.get("screen_count"),
                "compositor": window.get("compositor"),
                "in_terminal": window.get("in_terminal"),
            },
            "frame": frame.metadata(),
            "limits": {
                "actions_executed": self.actions_executed,
                "model_calls": self.model_calls,
            },
        }
        try:
            from .userconfig import note_for_app

            note = note_for_app(window.get("app_id"))
            if note:
                state["app_note"] = note
        except Exception:
            pass
        from .brain.base import BrainRequest

        return BrainRequest(
            instruction=self.instruction,
            state=state,
            frames_jpeg=[frame.jpeg],
            frame_width=frame.width,
            frame_height=frame.height,
            cancel_event=self._cancel_current,
        )

    def _call_brain(self, request):
        if self.abort_event.is_set():
            raise SessionStopped("aborted")
        coro = self.brain.complete(request)

        async def runner():
            return await coro

        try:
            # Run in a private event loop; cancellation closes sockets via brain.cancel().
            loop_result = asyncio.run(runner())
        except Exception as exc:
            if self.abort_event.is_set():
                raise SessionStopped("aborted") from exc
            if self._pause_requested.is_set():
                raise SessionPaused("human activity") from exc
            raise
        if self.abort_event.is_set():
            raise SessionStopped("aborted")
        if self._pause_requested.is_set():
            raise SessionPaused("human activity")
        return loop_result

    def _log_turn(self, envelope: dict, frame: CapturedFrame) -> None:
        try:
            self.logger.write(
                {
                    "event": "turn",
                    "session_id": self.session_id,
                    "actions_count": len(envelope.get("actions") or []),
                    "action_types": [a.get("type") for a in envelope.get("actions") or []],
                    "active_model": getattr(self.brain, "active_model", None),
                    "repair_used": bool(getattr(self.brain, "last_repair_used", False)),
                    "run_mode": self.mode,
                    "capture_mode": self.capture_mode,
                }
            )
        except Exception:
            pass

    def _action_result(
        self,
        action: dict,
        *,
        ok: bool,
        status: str,
        error: str | None = None,
        duration_ms: int | None = None,
    ) -> None:
        entry = {
            "type": action.get("type"),
            "ok": ok,
            "status": status,
            "error": (error or "")[:160] if error else None,
            "duration_ms": duration_ms,
        }
        self.last_actions.append(entry)
        if len(self.last_actions) > 20:
            self.last_actions = self.last_actions[-20:]
        try:
            self.logger.write(
                {
                    "event": "action",
                    "session_id": self.session_id,
                    "type": action.get("type"),
                    "ok": ok,
                    "status": status,
                    "duration_ms": duration_ms,
                }
            )
        except Exception:
            pass

    def _confirm(self, action: dict, *, question: str | None, reason: str, context: dict) -> bool:
        if self.confirm_cb is None:
            return False
        self._confirm_cancel = threading.Event()
        result = {"approved": False, "done": threading.Event()}

        def worker() -> None:
            approved = False
            try:
                try:
                    approved = bool(
                        self.confirm_cb(
                            action,
                            question=question,
                            reason=reason,
                            context=context,
                            timeout=self.limits.confirm_timeout_s,
                            cancel_event=self._confirm_cancel,
                        )
                    )
                except TypeError as te:
                    if "cancel_event" not in str(te):
                        raise
                    try:
                        approved = bool(
                            self.confirm_cb(
                                action,
                                question=question,
                                reason=reason,
                                context=context,
                                timeout=self.limits.confirm_timeout_s,
                            )
                        )
                    except TypeError:
                        approved = bool(self.confirm_cb(action, question, reason, context))
            except Exception:
                approved = False
            finally:
                result["approved"] = approved
                result["done"].set()

        threading.Thread(target=worker, name="qviendo-confirm-wait", daemon=True).start()
        deadline = time.monotonic() + float(self.limits.confirm_timeout_s)
        while not result["done"].is_set():
            if self.abort_event.is_set() or self._confirm_cancel.is_set():
                self._confirm_cancel.set()
                return False
            if time.monotonic() >= deadline:
                self._confirm_cancel.set()
                return False
            result["done"].wait(0.01)
        return bool(result["approved"])

    def _context_for(self, prev_type: str | None) -> dict:
        try:
            window = self.window_context_fn() or {}
        except Exception:
            window = {}
        context = dict(self.pass_context_extra)
        context.update(
            {
                "window_title": window.get("window_title"),
                "window_id": window.get("window_id"),
                "app_id": window.get("app_id"),
                "workspace": window.get("workspace"),
                "monitor": window.get("monitor"),
                "geometry": window.get("geometry"),
                "in_terminal": bool(window.get("in_terminal"))
                or self._looks_terminal(window),
            }
        )
        if prev_type is not None:
            context["prev_action_type"] = prev_type
            if "window_id" in context:
                context["prev_action_window"] = context["window_id"]
        return context

    def _annotate_desktop(self, annotation: dict, frame: CapturedFrame) -> bool:
        """Send an annotation already mapped to global desktop pixels.

        Coordinates are scaled with the same frame→desktop mapping as actions
        (``frame_width/height=None`` tells the overlay to draw at those desktop
        pixels without scaling again).
        """
        if self.overlay_client is None:
            return False
        scaled = self._scale_action_to_desktop(annotation, frame)
        try:
            return bool(
                self.overlay_client.annotate(
                    scaled, frame_width=None, frame_height=None, timeout=0.2
                )
            )
        except TypeError:
            try:
                return bool(self.overlay_client.annotate(scaled))
            except Exception:
                return False
        except Exception:
            return False

    @staticmethod
    def _preview_annotation(action: dict, label: str) -> dict | None:
        if not isinstance(action, dict):
            return None
        atype = action.get("type")
        lab = str(label or "haría")[:78]
        if atype in ("click", "double_click", "right_click"):
            return {
                "type": "annotate",
                "shape": "circle",
                "x": action["x"],
                "y": action["y"],
                "r": 28,
                "label": lab[:80],
                "ttl_ms": 5000,
            }
        if atype == "drag":
            src = action.get("from") or [0, 0]
            dst = action.get("to") or [0, 0]
            return {
                "type": "annotate",
                "shape": "arrow",
                "x": src[0],
                "y": src[1],
                "to": [dst[0], dst[1]],
                "label": lab[:80],
                "ttl_ms": 5000,
            }
        if atype == "scroll":
            return {
                "type": "annotate",
                "shape": "circle",
                "x": action["x"],
                "y": action["y"],
                "r": 24,
                "label": lab[:80],
                "ttl_ms": 5000,
            }
        if atype == "type_text":
            return {
                "type": "annotate",
                "shape": "text",
                "x": 24,
                "y": 48,
                "label": (lab + ": " + str(action.get("text", ""))[:40])[:80],
                "ttl_ms": 5000,
            }
        if atype == "press_key":
            return {
                "type": "annotate",
                "shape": "text",
                "x": 24,
                "y": 72,
                "label": (lab + ": " + str(action.get("keys", ""))[:50])[:80],
                "ttl_ms": 5000,
            }
        if atype == "open_app":
            return {
                "type": "annotate",
                "shape": "text",
                "x": 24,
                "y": 96,
                "label": (lab + ": " + str(action.get("name", ""))[:50])[:80],
                "ttl_ms": 5000,
            }
        return None

    def _handle_preview_actions(
        self, actions: list[dict], frame: CapturedFrame
    ) -> tuple[SessionState, str | None]:
        """dry-run/guide: validate+policy+annotate once, execute nothing."""
        prev_type: str | None = None
        summaries: list[str] = []
        for action in actions:
            if self.abort_event.is_set():
                return SessionState.ABORTED, self.reason or "stopped"
            atype = action.get("type")
            if atype == "done":
                self._action_result(action, ok=True, status="preview_done")
                summaries.append("done")
                prev_type = atype
                continue
            context = self._context_for(prev_type)
            if atype == "annotate":
                sent = self._annotate_desktop(action, frame)
                self._action_result(
                    action,
                    ok=True,
                    status="annotate_overlay_sent" if sent else "annotate_overlay_only",
                )
                prev_type = atype
                continue
            decision = policy_decide(action, context)
            if decision.denied:
                status = "preview_denied_by_policy"
                label = "denegada por policy"
                ok = False
                err = "; ".join(decision.reasons)
            elif decision.needs_confirm or atype == "ask_confirm":
                status = "preview_requires_confirm"
                label = "requeriría confirmación"
                ok = True
                err = None
            else:
                status = "preview_guide" if self.mode == "guide" else "preview_proposed"
                label = "guía" if self.mode == "guide" else "haría"
                ok = True
                err = None
            target_action = action
            if atype == "ask_confirm":
                proposed = action.get("proposed")
                target_action = proposed if isinstance(proposed, dict) else action
                q = str(action.get("question") or "").strip()[:40]
                if q:
                    label = (label + ": " + q)[:78]
            ann = self._preview_annotation(target_action, label)
            sent = self._annotate_desktop(ann, frame) if ann is not None else False
            self._action_result(action, ok=ok, status=status, error=err)
            desc = atype or "?"
            if atype == "type_text":
                desc += f" {str(action.get('text', ''))[:20]!r}"
            elif atype == "press_key":
                desc += f" {action.get('keys')}"
            elif atype == "open_app":
                desc += f" {action.get('name')}"
            summaries.append(f"{label} {desc}" + ("" if ann is None else ("" if sent else " (sin overlay)")))
            prev_type = atype
        summary_text = "; ".join(summaries)[:1200]
        if self.mode == "guide":
            prefix = "Guía (no ejecuto): "
        else:
            prefix = "dry-run (no ejecuto): "
        base = self._say.strip()
        self._say = ((base + " · " if base else "") + prefix + summary_text)[:2000]
        self._push_overlay_state()
        return SessionState.DONE, self.mode.replace("-", "_") + "_done"

    def _process_actions(self, actions: list[dict], frame: CapturedFrame) -> tuple[SessionState, str] | None:
        prev_type: str | None = None
        for action in actions:
            if self.abort_event.is_set():
                return SessionState.ABORTED, self.reason or "stopped"
            if self._pause_requested.is_set():
                self._handle_pause()
                continue
            atype = action.get("type")
            if atype == "done":
                self._action_result(action, ok=True, status="done")
                return SessionState.DONE, "done"
            if self.actions_executed >= self.limits.max_actions:
                return SessionState.DONE, "limit_actions"
            context = self._context_for(prev_type)
            if atype == "annotate":
                sent = self._annotate_desktop(action, frame)
                prev_type = atype
                self._action_result(
                    action,
                    ok=True,
                    status="annotate_overlay_sent" if sent else "annotate_overlay_only",
                )
                continue
            if atype == "ask_confirm":
                if self.actions_executed >= self.limits.max_actions:
                    return SessionState.DONE, "limit_actions"
                proposed = action.get("proposed") or {}
                try:
                    proposed_norm = validate_envelope(
                        {
                            "protocol": 1,
                            "say": "confirmado",
                            "actions": [proposed],
                        },
                        frame_width=frame.width,
                        frame_height=frame.height,
                    )["actions"][0]
                except ActionValidationError as exc:
                    self._action_result(action, ok=False, status="denied_by_policy", error="invalid_proposed")
                    prev_type = atype
                    continue
                initial_pdec = policy_decide(proposed_norm, context)
                if initial_pdec.denied:
                    self._action_result(
                        proposed_norm,
                        ok=False,
                        status="denied_by_policy",
                        error="; ".join(initial_pdec.reasons),
                    )
                    prev_type = atype
                    continue
                self._set_state(SessionState.WAITING_CONFIRM)
                approved = self._confirm(
                    proposed_norm,
                    question=action.get("question"),
                    reason=str(action.get("reason") or "ask_confirm"),
                    context=context,
                )
                if self.abort_event.is_set():
                    return SessionState.ABORTED, self.reason or "stopped"
                if not approved:
                    self._action_result(
                        action,
                        ok=False,
                        status="denied_by_user",
                        error="confirm_denied_or_timeout",
                    )
                    prev_type = atype
                    continue
                fresh_ctx = self._context_for(prev_type)
                pdec = policy_decide(proposed_norm, fresh_ctx)
                if pdec.denied:
                    self._action_result(
                        proposed_norm,
                        ok=False,
                        status="denied_by_policy",
                        error="revalidation_denied",
                    )
                    prev_type = atype
                    continue
                if pdec.needs_confirm and not initial_pdec.needs_confirm:
                    self._action_result(
                        proposed_norm,
                        ok=False,
                        status="denied_by_policy",
                        error="revalidation_requires_confirm",
                    )
                    prev_type = atype
                    continue
                final = self._execute_one(proposed_norm, frame, fresh_ctx, confirmed=True)
                if final is not None:
                    return final
                prev_type = proposed_norm.get("type") or atype
                continue

            # policy per action
            decision = policy_decide(action, context)
            if decision.denied:
                self._action_result(
                    action,
                    ok=False,
                    status="denied_by_policy",
                    error="; ".join(decision.reasons),
                )
                prev_type = atype
                continue
            if decision.needs_confirm:
                self._set_state(SessionState.WAITING_CONFIRM)
                approved = self._confirm(
                    action,
                    question=None,
                    reason="; ".join(decision.reasons) or "policy_confirm",
                    context=context,
                )
                if self.abort_event.is_set():
                    return SessionState.ABORTED, self.reason or "stopped"
                if not approved:
                    self._action_result(
                        action,
                        ok=False,
                        status="denied_by_user",
                        error="confirm_denied_or_timeout",
                    )
                    # Do not execute remaining actions of this turn after a denial.
                    return None
                fresh_ctx = self._context_for(prev_type)
                redec = policy_decide(action, fresh_ctx)
                if redec.denied:
                    self._action_result(
                        action,
                        ok=False,
                        status="denied_by_policy",
                        error="revalidation_denied",
                    )
                    prev_type = atype
                    continue
                context = fresh_ctx
            # loop detection: same action + same frame seen twice
            action_key = json.dumps(action, sort_keys=True, separators=(",", ":"))
            loop_key = (action_key, getattr(frame, "sha256", ""))
            seen = self._seen_action_frame.get(loop_key, 0) + 1
            self._seen_action_frame[loop_key] = seen
            if seen >= self.limits.loop_repeats:
                self._action_result(action, ok=False, status="loop_detected", error="loop_detected")
                return SessionState.PAUSED, "loop_detected"
            final = self._execute_one(action, frame, context, confirmed=False)
            if final is not None:
                return final
            prev_type = atype
        return None

    @staticmethod
    def _looks_terminal(window: dict) -> bool:
        app = str(window.get("app_id") or "").lower()
        title = str(window.get("window_title") or "").lower()
        if any(x in app for x in ("terminal", "alacritty", "kitty", "foot", "wezterm", "konsole", "xterm")):
            return True
        return any(x in title for x in (" - bash", " - zsh", " - fish", "/bin/sh", "terminal"))

    def _execute_one(
        self,
        action: dict,
        frame: CapturedFrame,
        context: dict,
        *,
        confirmed: bool,
    ) -> tuple[SessionState, str] | None:
        if self.abort_event.is_set():
            return SessionState.ABORTED, self.reason or "stopped"
        if self._pause_requested.is_set():
            self._handle_pause()
            return None
        self._set_state(SessionState.EXECUTING)
        t0 = self.clock()
        try:
            if action.get("type") == "open_app":
                from .local_actions import launch_app

                result = launch_app(str(action.get("name", "")))
            else:
                exec_action = self._scale_action_to_desktop(action, frame)
                result = self.executor.execute_action(exec_action, abort_event=self._cancel_current)
            ok = bool(result.get("ok", True)) if isinstance(result, dict) else True
            dur = int(max(0.0, self.clock() - t0) * 1000)
            self.actions_executed += 1
            self._action_result(
                action,
                ok=ok,
                status="executed" if ok else "executor_error",
                error=None if ok else str((result or {}).get("error") if isinstance(result, dict) else ""),
                duration_ms=dur,
            )
            if ok:
                self._last_progress_at = self.clock()
                self.consecutive_errors = 0
                self.last_error = None
            else:
                self.consecutive_errors += 1
                self.last_error = "executor: action_failed" 
        except Exception as exc:  # noqa: BLE001
            if self.abort_event.is_set():
                return SessionState.ABORTED, self.reason or "stopped"
            if self._pause_requested.is_set():
                self._handle_pause()
                return None
            self.actions_executed += 1
            self.consecutive_errors += 1
            self.last_error = f"executor: {type(exc).__name__}"
            dur = int(max(0.0, self.clock() - t0) * 1000)
            self._action_result(
                action,
                ok=False,
                status="executor_error",
                error=type(exc).__name__,
                duration_ms=dur,
            )
        if self.abort_event.is_set():
            return SessionState.ABORTED, self.reason or "stopped"
        if self._pause_requested.is_set():
            self._handle_pause()
            return None
        if self.consecutive_errors >= self.limits.max_consecutive_errors:
            return SessionState.PAUSED, "consecutive_errors"
        self._set_state(SessionState.OBSERVING)
        return None

    @staticmethod
    def _scale_action_to_desktop(action: dict, frame: CapturedFrame) -> dict:
        """Map frame-pixel coordinates (model contract) to global desktop pixels.

        The frame is a downscaled JPEG of the captured output (e.g.
        1920x1080 output -> 1280x720 frame). Scale = output.width/frame.width
        (output.width == frame.orig_width) and add the output's global origin
        (output_rect.x/y) so CUL click/scroll/drag receive desktop coordinates.
        If no output metadata exists (full-desktop fallback ``grim -``), scale
        by frame.orig_width/height with a (0,0) origin.
        """
        base_x = 0.0
        base_y = 0.0
        out_w = None
        out_h = None
        rect = getattr(frame, "output_rect", None)
        if isinstance(rect, dict):
            rx, ry, rw, rh = (
                rect.get("x"),
                rect.get("y"),
                rect.get("width"),
                rect.get("height"),
            )
            if all(
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and math.isfinite(float(v))
                for v in (rx, ry, rw, rh)
            ):
                if float(rw) > 0 and float(rh) > 0:
                    base_x = float(rx)
                    base_y = float(ry)
                    out_w = float(rw)
                    out_h = float(rh)
        if out_w is None or out_h is None:
            out_w = getattr(frame, "orig_width", None)
            out_h = getattr(frame, "orig_height", None)
        try:
            sx = float(out_w) / float(frame.width)
            sy = float(out_h) / float(frame.height)
        except (AttributeError, TypeError, ValueError, ZeroDivisionError):
            return action
        if abs(sx - 1.0) < 1e-9 and abs(sy - 1.0) < 1e-9 and base_x == 0.0 and base_y == 0.0:
            return action
        atype = action.get("type")
        if atype in ("click", "double_click", "right_click", "scroll"):
            if "x" in action and "y" in action:
                out = dict(action)
                out["x"] = float(action["x"]) * sx + base_x
                out["y"] = float(action["y"]) * sy + base_y
                return out
        if atype == "drag":
            out = dict(action)
            for key in ("from", "to"):
                val = action.get(key)
                if isinstance(val, (list, tuple)) and len(val) == 2:
                    out[key] = [
                        float(val[0]) * sx + base_x,
                        float(val[1]) * sy + base_y,
                    ]
            return out
        if atype == "annotate":
            out = dict(action)
            if "x" in action and "y" in action:
                out["x"] = float(action["x"]) * sx + base_x
                out["y"] = float(action["y"]) * sy + base_y
            val_to = action.get("to")
            if isinstance(val_to, (list, tuple)) and len(val_to) == 2:
                out["to"] = [
                    float(val_to[0]) * sx + base_x,
                    float(val_to[1]) * sy + base_y,
                ]
            if "r" in action and isinstance(action["r"], (int, float)) and not isinstance(action["r"], bool):
                out["r"] = float(action["r"]) * ((sx + sy) / 2.0)
            return out
        return action

    def _hide_overlay_end(self, keep_annotations: bool = False) -> None:
        if self.overlay_client is None:
            return
        if not keep_annotations:
            try:
                self.overlay_client.clear(timeout=0.2)
            except Exception:
                pass
        try:
            self.overlay_client.state(
                state="IDLE", reason=None, say="", instruction="",
                active_model=getattr(self.brain, "active_model", None),
                timeout=0.2,
            )
        except Exception:
            pass
        if keep_annotations:
            # Preview annotations must stay visible until their TTL expires
            # (or until the next session/stop clears them). Hide only HUD/panel/modal.
            hide_ui = getattr(self.overlay_client, "hide_ui", None)
            if callable(hide_ui):
                try:
                    hide_ui(timeout=0.5)
                except Exception:
                    pass
            return
        try:
            self.overlay_client.hide(9999, timeout=0.5)
        except Exception:
            pass


__all__ = [
    "SessionController",
    "SessionLimits",
    "SessionLog",
    "SessionPaused",
    "SessionStopped",
    "focused_window_context",
]

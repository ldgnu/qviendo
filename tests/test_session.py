import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

from qviendo.brain.base import BrainCancelled, BrainProtocolError
from qviendo.capture import CapturedFrame
from qviendo.session import SessionController, SessionLimits, SessionLog
from qviendo.state import SessionState


def frame(sha: str = "frameA", width: int = 640, height: int = 360) -> CapturedFrame:
    return CapturedFrame(
        jpeg=b"\xff\xd8" + sha.encode() + b"\xff\xd9",
        width=width,
        height=height,
        orig_width=width,
        orig_height=height,
        sha256=sha,
        signature=(1,),
        tile_cols=1,
        tile_rows=1,
    )


def env(*actions):
    return {
        "protocol": 1,
        "say": "ok",
        "heard_text": None,
        "actions": list(actions),
    }


DONE_ENV = env({"type": "done", "summary": "listo", "ok": True})


class FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class FakeBrain:
    def __init__(self, items):
        self.items = list(items)
        self.calls = []
        self.active_model = "test/model"
        self.last_error = None
        self.last_num_attempts = 1
        self.last_repair_used = False
        self.started = threading.Event()
        self.release = threading.Event()
        self.cancelled = threading.Event()
        self.cancel_calls = 0

    def cancel(self) -> None:
        self.cancel_calls += 1
        self.cancelled.set()

    async def complete(self, request):
        self.calls.append(request)
        self.cancelled.clear()
        item = self.items.pop(0) if self.items else DONE_ENV
        if item == "block":
            self.started.set()
            while not self.release.is_set():
                if self.cancelled.is_set() or (
                    request.cancel_event is not None and request.cancel_event.is_set()
                ):
                    raise BrainCancelled("cancelled")
                await asyncio.sleep(0.005)
        if isinstance(item, Exception):
            raise item
        return item


class FakeExecutor:
    def __init__(self):
        self.actions = []
        self.closed = 0
        self.aborted = 0

    def execute_action(self, action, abort_event=None):
        self.actions.append(dict(action))
        return {"ok": True}

    def close(self):
        self.closed += 1

    def abort(self):
        self.aborted += 1


class BlockingExecutor(FakeExecutor):
    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.stopped = threading.Event()

    def execute_action(self, action, abort_event=None):
        self.actions.append(dict(action))
        self.started.set()
        while not self.stopped.is_set():
            if abort_event is not None and abort_event.is_set():
                raise RuntimeError("aborted")
            time.sleep(0.005)
        return {"ok": True}


def make_capture(frames):
    frames = list(frames)
    idx = {"i": 0}

    def capture_fn(seq):
        if idx["i"] < len(frames):
            f = frames[idx["i"]]
            idx["i"] += 1
            return f
        return frames[-1]

    return capture_fn


class TestSession(unittest.TestCase):
    def _make(self, td, instruction, brain, executor, *, frames=None, limits=None,
              confirm_cb=None, window=None, on_state=None, clock=None,
              pass_context_extra=None, capture_fn=None, overlay_client=None,
              mode="drive", capture_mode="output"):
        log = SessionLog(Path(td) / "sessions.jsonl")
        sess = SessionController(
            instruction,
            brain=brain,
            executor=executor,
            capture_fn=capture_fn or make_capture(frames or [frame()]),
            window_context_fn=lambda: window or {"app_id": "app", "window_title": "Ventana", "window_id": "w1"},
            confirm_cb=confirm_cb,
            overlay_client=overlay_client,
            logger=log,
            limits=limits or SessionLimits(no_progress_s=1000, max_duration_s=1000),
            on_state=on_state,
            clock=clock or time.monotonic,
            pass_context_extra=pass_context_extra,
            mode=mode,
            capture_mode=capture_mode,
        )
        return sess, log

    def test_full_cycle_observe_think_execute_done_and_log_metadata_only(self):
        with tempfile.TemporaryDirectory() as td:
            states = []
            brain = FakeBrain([env({"type": "click", "x": 123, "y": 234}), DONE_ENV])
            executor = FakeExecutor()
            confirm_calls = []
            sess, log = self._make(
                td,
                "SECRET_INSTRUCTION",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                on_state=lambda s, info: states.append(s),
                window={"app_id": "app", "window_title": "SECRET_WINDOW_TITLE", "window_id": "w1"},
                confirm_cb=lambda *a, **k: confirm_calls.append((a, k)) or True,
            )
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(sess.reason, "done")
            self.assertEqual(sess.actions_executed, 1)
            self.assertEqual(sess.model_calls, 2)
            self.assertEqual(len(executor.actions), 1)
            self.assertEqual(executor.actions[0]["type"], "click")
            self.assertEqual(confirm_calls, [])
            for expected in ("STARTING", "OBSERVING", "THINKING", "EXECUTING", "DONE"):
                self.assertIn(expected, states)
            # metadata-only log: no instruction/window/coordinates/text/say
            path = Path(td) / "sessions.jsonl"
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            raw = path.read_text()
            self.assertNotIn("SECRET_INSTRUCTION", raw)
            self.assertNotIn("SECRET_WINDOW_TITLE", raw)
            forbidden_keys = {"instruction", "window_title", "say", "x", "y", "text", "summary", "coordinates"}
            for line in raw.splitlines():
                rec = json.loads(line)
                self.assertFalse(forbidden_keys & set(rec.keys()), rec)
            # brain received instruction/state/frame in memory
            self.assertEqual(brain.calls[0].instruction, "SECRET_INSTRUCTION")
            self.assertEqual(len(brain.calls[0].frames_jpeg), 1)
            self.assertEqual(brain.calls[0].state["focused_window"]["window_title"], "SECRET_WINDOW_TITLE")

    def test_confirm_approve_executes_only_after_approval(self):
        with tempfile.TemporaryDirectory() as td:
            confirm_calls = []
            brain = FakeBrain([env({"type": "click", "x": 10, "y": 10}), DONE_ENV])
            executor = FakeExecutor()

            def confirm(action, **kwargs):
                self.assertEqual(executor.actions, [])
                confirm_calls.append((action, kwargs))
                return True

            sess, _ = self._make(
                td,
                "enviar",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                window={"app_id": "browser", "window_title": "Enviar mensaje", "window_id": "w1"},
                confirm_cb=confirm,
            )
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(len(confirm_calls), 1)
            self.assertIn("sensitive", confirm_calls[0][1]["reason"])
            self.assertEqual(len(executor.actions), 1)
            self.assertEqual(executor.actions[0]["type"], "click")

    def test_confirm_deny_does_not_execute(self):
        with tempfile.TemporaryDirectory() as td:
            brain = FakeBrain([env({"type": "click", "x": 10, "y": 10}), DONE_ENV])
            executor = FakeExecutor()
            calls = []

            def confirm(action, **kwargs):
                calls.append(action)
                return False

            sess, log = self._make(
                td,
                "enviar",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                window={"app_id": "browser", "window_title": "Borrar archivo", "window_id": "w1"},
                confirm_cb=confirm,
            )
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(len(calls), 1)
            self.assertEqual(executor.actions, [])
            raw = Path(log.path).read_text()
            self.assertIn("denied_by_user", raw)

    def test_ask_confirm_approved_executes_proposed_action(self):
        with tempfile.TemporaryDirectory() as td:
            brain = FakeBrain(
                [
                    env(
                        {
                            "type": "ask_confirm",
                            "question": "¿Seguro?",
                            "reason": "ambiguo",
                            "proposed": {"type": "click", "x": 5, "y": 6},
                        }
                    ),
                    DONE_ENV,
                ]
            )
            executor = FakeExecutor()
            calls = []

            def confirm(action, **kwargs):
                calls.append((action, kwargs))
                return True

            sess, _ = self._make(
                td,
                "hacelo",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                confirm_cb=confirm,
            )
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][1]["question"], "¿Seguro?")
            self.assertEqual(executor.actions[0]["x"], 5)
            self.assertEqual(executor.actions[0]["y"], 6)

    def test_policy_deny_password_field_does_not_execute_or_log_secret(self):
        with tempfile.TemporaryDirectory() as td:
            brain = FakeBrain([env({"type": "type_text", "text": "SECRET_PASSWORD_TEXT"}), DONE_ENV])
            executor = FakeExecutor()
            sess, log = self._make(
                td,
                "escribir",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                pass_context_extra={"field_role": "password"},
            )
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(executor.actions, [])
            raw = Path(log.path).read_text()
            self.assertIn("denied_by_policy", raw)
            self.assertNotIn("SECRET_PASSWORD_TEXT", raw)

    def test_limit_model_calls(self):
        with tempfile.TemporaryDirectory() as td:
            counter = {"n": 0}

            def capture_fn(seq):
                counter["n"] += 1
                return frame(f"F{counter['n']}")

            brain = FakeBrain(
                [
                    env({"type": "click", "x": 1, "y": 1}),
                    env({"type": "click", "x": 2, "y": 2}),
                    env({"type": "click", "x": 3, "y": 3}),
                ]
            )
            executor = FakeExecutor()
            limits = SessionLimits(max_model_calls=2, max_actions=100, no_progress_s=1000, max_duration_s=1000)
            sess, _ = self._make(
                td, "x", brain, executor, capture_fn=capture_fn, limits=limits
            )
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(sess.reason, "limit_model_calls")
            self.assertEqual(sess.model_calls, 2)
            self.assertEqual(len(executor.actions), 2)

    def test_limit_actions(self):
        with tempfile.TemporaryDirectory() as td:
            counter = {"n": 0}

            def capture_fn(seq):
                counter["n"] += 1
                return frame(f"F{counter['n']}")

            brain = FakeBrain(
                [
                    env(
                        {"type": "click", "x": 1, "y": 1},
                        {"type": "click", "x": 2, "y": 2},
                    )
                ]
            )
            executor = FakeExecutor()
            limits = SessionLimits(max_actions=1, max_model_calls=10, no_progress_s=1000, max_duration_s=1000)
            sess, _ = self._make(td, "x", brain, executor, capture_fn=capture_fn, limits=limits)
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(sess.reason, "limit_actions")
            self.assertEqual(len(executor.actions), 1)

    def test_no_progress_limit(self):
        with tempfile.TemporaryDirectory() as td:
            clock = FakeClock(0.0)
            calls = {"n": 0}

            def capture_fn(seq):
                calls["n"] += 1
                if calls["n"] == 2:
                    clock.advance(10.0)
                return frame("SAME")

            brain = FakeBrain([env({"type": "click", "x": 1, "y": 1}), RuntimeError("boom")])
            executor = FakeExecutor()
            limits = SessionLimits(no_progress_s=5.0, max_duration_s=1000, max_consecutive_errors=5)
            sess, _ = self._make(td, "x", brain, executor, capture_fn=capture_fn, limits=limits, clock=clock)
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(sess.reason, "no_progress")

    def test_consecutive_errors_pause(self):
        with tempfile.TemporaryDirectory() as td:
            counter = {"n": 0}

            def capture_fn(seq):
                counter["n"] += 1
                return frame(f"F{counter['n']}")

            brain = FakeBrain([RuntimeError("e1"), RuntimeError("e2"), RuntimeError("e3")])
            executor = FakeExecutor()
            limits = SessionLimits(max_consecutive_errors=2, no_progress_s=1000, max_duration_s=1000)
            sess, _ = self._make(td, "x", brain, executor, capture_fn=capture_fn, limits=limits)
            final = sess.run()
            self.assertEqual(final, "PAUSED")
            self.assertEqual(sess.reason, "consecutive_errors")
            self.assertEqual(sess.model_calls, 2)

    def test_loop_detection_same_action_and_frame(self):
        with tempfile.TemporaryDirectory() as td:
            action = {"type": "click", "x": 50, "y": 60}
            brain = FakeBrain([env(action), env(action), env(action)])
            executor = FakeExecutor()
            sess, _ = self._make(td, "x", brain, executor, frames=[frame("SAME")])
            final = sess.run()
            self.assertEqual(final, "PAUSED")
            self.assertEqual(sess.reason, "loop_detected")
            self.assertEqual(len(executor.actions), 1)

    def test_human_pause_in_thinking_then_resume(self):
        with tempfile.TemporaryDirectory() as td:
            states = []
            think = threading.Event()
            paused = threading.Event()

            def on_state(s, info):
                states.append(s)
                if s == "THINKING":
                    think.set()
                if s == "PAUSED_HUMAN":
                    paused.set()

            brain = FakeBrain(["block", DONE_ENV])
            executor = FakeExecutor()
            sess, log = self._make(
                td,
                "x",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                on_state=on_state,
            )
            t = threading.Thread(target=sess.run)
            t.start()
            self.assertTrue(think.wait(1.0))
            self.assertTrue(sess.notify_human_activity("key"))
            self.assertTrue(paused.wait(1.0))
            self.assertEqual(sess.state, SessionState.PAUSED_HUMAN)
            self.assertEqual(executor.actions, [])
            self.assertTrue(brain.cancel_calls >= 1)
            self.assertTrue(sess.resume())
            t.join(2.0)
            self.assertFalse(t.is_alive())
            self.assertEqual(sess.state, SessionState.DONE)
            self.assertEqual(executor.actions, [])
            self.assertIn("PAUSED_HUMAN", states)

    def test_stop_under_200ms_cancels_inflight_brain(self):
        with tempfile.TemporaryDirectory() as td:
            brain = FakeBrain(["block"])
            executor = FakeExecutor()
            sess, _ = self._make(td, "x", brain, executor, frames=[frame("A")])
            t = threading.Thread(target=sess.run)
            t.start()
            self.assertTrue(brain.started.wait(1.0))
            t0 = time.monotonic()
            sess.stop("kill")
            elapsed = time.monotonic() - t0
            t.join(0.2)
            self.assertLess(elapsed, 0.2)
            self.assertFalse(t.is_alive())
            self.assertEqual(sess.state, SessionState.ABORTED)
            self.assertTrue(brain.cancel_calls >= 1)
            self.assertTrue(executor.aborted >= 1)

    def test_double_esc_aborts(self):
        with tempfile.TemporaryDirectory() as td:
            brain = FakeBrain(["block"])
            executor = FakeExecutor()
            sess, _ = self._make(td, "x", brain, executor, frames=[frame("A")])
            t = threading.Thread(target=sess.run)
            t.start()
            self.assertTrue(brain.started.wait(1.0))
            t0 = time.monotonic()
            sess.notify_double_esc()
            t.join(0.2)
            self.assertLess(time.monotonic() - t0, 0.2)
            self.assertFalse(t.is_alive())
            self.assertEqual(sess.state, SessionState.ABORTED)
            self.assertEqual(sess.reason, "double_esc")

    def test_double_esc_wakes_confirm_cb_in_waiting_confirm(self):
        with tempfile.TemporaryDirectory() as td:
            started = threading.Event()
            brain = FakeBrain([env({"type": "click", "x": 10, "y": 10}), DONE_ENV])
            executor = FakeExecutor()

            def confirm(action, *, question, reason, context, timeout, cancel_event=None):
                started.set()
                if cancel_event is not None:
                    cancel_event.wait(5.0)
                return False

            sess, _ = self._make(
                td,
                "enviar",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                window={"app_id": "browser", "window_title": "Enviar mensaje", "window_id": "w1"},
                confirm_cb=confirm,
            )
            t = threading.Thread(target=sess.run)
            t.start()
            self.assertTrue(started.wait(1.0))
            t0 = time.monotonic()
            sess.notify_double_esc()
            t.join(0.3)
            self.assertLess(time.monotonic() - t0, 0.2)
            self.assertFalse(t.is_alive())
            self.assertEqual(sess.state, SessionState.ABORTED)
            self.assertEqual(executor.actions, [])

    def test_confirm_timeout_denies_without_executing(self):
        with tempfile.TemporaryDirectory() as td:
            block = threading.Event()
            brain = FakeBrain([env({"type": "click", "x": 10, "y": 10}), DONE_ENV])
            executor = FakeExecutor()

            def confirm(action, **kwargs):
                block.wait(5.0)
                return True

            limits = SessionLimits(confirm_timeout_s=0.05, no_progress_s=1000, max_duration_s=1000)
            sess, log = self._make(
                td,
                "enviar",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                window={"app_id": "browser", "window_title": "Enviar mensaje", "window_id": "w1"},
                confirm_cb=confirm,
                limits=limits,
            )
            t0 = time.monotonic()
            final = sess.run()
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertEqual(final, "DONE")
            self.assertEqual(executor.actions, [])
            self.assertIn("denied_by_user", Path(log.path).read_text())
            block.set()

    def test_revalidation_after_ask_confirm_context_change_blocks_execution(self):
        with tempfile.TemporaryDirectory() as td:
            state = {"window": {"app_id": "app", "window_title": "Ventana", "window_id": "w1"}}
            brain = FakeBrain(
                [
                    env(
                        {
                            "type": "ask_confirm",
                            "question": "¿Seguro?",
                            "reason": "propuesto",
                            "proposed": {"type": "click", "x": 5, "y": 6},
                        }
                    ),
                    DONE_ENV,
                ]
            )
            executor = FakeExecutor()

            def confirm(action, **kwargs):
                state["window"] = {"app_id": "app", "window_title": "Borrar archivo", "window_id": "w1"}
                return True

            sess, log = self._make(
                td,
                "x",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                window={"app_id": "app", "window_title": "Ventana", "window_id": "w1"},
                confirm_cb=confirm,
            )
            sess.window_context_fn = lambda: state["window"]
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(executor.actions, [])
            self.assertIn("denied_by_policy", Path(log.path).read_text())

    def test_revalidation_after_policy_confirm_to_deny_blocks_execution(self):
        with tempfile.TemporaryDirectory() as td:
            state = {"window": {"app_id": "browser", "window_title": "Enviar mensaje", "window_id": "w1"}}
            brain = FakeBrain([env({"type": "click", "x": 10, "y": 10}), DONE_ENV])
            executor = FakeExecutor()

            def confirm(action, **kwargs):
                state["window"] = {"app_id": "org.keepassxc.KeePassXC", "window_title": "Vault", "window_id": "w2"}
                return True

            sess, log = self._make(
                td,
                "x",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                window=state["window"],
                confirm_cb=confirm,
            )
            sess.window_context_fn = lambda: state["window"]
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(executor.actions, [])
            self.assertIn("denied_by_policy", Path(log.path).read_text())

    def test_human_pause_during_executing(self):
        with tempfile.TemporaryDirectory() as td:
            states = []
            paused = threading.Event()

            def on_state(s, info):
                states.append(s)
                if s == "PAUSED_HUMAN":
                    paused.set()

            brain = FakeBrain([env({"type": "click", "x": 1, "y": 2}), DONE_ENV])
            executor = BlockingExecutor()
            sess, _ = self._make(
                td,
                "x",
                brain,
                executor,
                frames=[frame("A"), frame("B")],
                on_state=on_state,
            )
            t = threading.Thread(target=sess.run)
            t.start()
            self.assertTrue(executor.started.wait(1.0))
            self.assertEqual(sess.state, SessionState.EXECUTING)
            self.assertTrue(sess.notify_human_activity("key"))
            self.assertTrue(paused.wait(1.0))
            self.assertEqual(sess.state, SessionState.PAUSED_HUMAN)
            self.assertTrue(sess.resume())
            t.join(2.0)
            self.assertFalse(t.is_alive())
            self.assertEqual(sess.state, SessionState.DONE)
            self.assertEqual(len(executor.actions), 1)
            self.assertIn("PAUSED_HUMAN", states)

    def test_limit_duration_10_minutes(self):
        with tempfile.TemporaryDirectory() as td:
            clock = FakeClock(0.0)
            calls = {"n": 0}

            def capture_fn(seq):
                calls["n"] += 1
                if calls["n"] == 1:
                    clock.advance(700.0)
                return frame(f"D{calls['n']}")

            brain = FakeBrain([env({"type": "click", "x": 1, "y": 1})])
            executor = FakeExecutor()
            limits = SessionLimits(max_duration_s=600, no_progress_s=1000, max_actions=100, max_model_calls=60)
            sess, _ = self._make(td, "x", brain, executor, capture_fn=capture_fn, limits=limits, clock=clock)
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(sess.reason, "limit_duration")

    def test_execution_errors_accumulate_across_turns(self):
        with tempfile.TemporaryDirectory() as td:
            class FailingExecutor(FakeExecutor):
                def execute_action(self, action, abort_event=None):
                    self.actions.append(dict(action))
                    return {"ok": False, "error": "boom"}

            counter = {"n": 0}

            def capture_fn(seq):
                counter["n"] += 1
                return frame(f"F{counter['n']}")

            brain = FakeBrain(
                [
                    env({"type": "click", "x": 11, "y": 11}),
                    env({"type": "click", "x": 12, "y": 12}),
                    env({"type": "click", "x": 13, "y": 13}),
                    env({"type": "click", "x": 14, "y": 14}),
                ]
            )
            executor = FailingExecutor()
            limits = SessionLimits(
                max_consecutive_errors=3, max_actions=100, max_model_calls=60,
                no_progress_s=1000, max_duration_s=1000,
            )
            sess, _ = self._make(td, "x", brain, executor, capture_fn=capture_fn, limits=limits)
            final = sess.run()
            self.assertEqual(final, "PAUSED")
            self.assertEqual(sess.reason, "consecutive_errors")
            self.assertEqual(sess.consecutive_errors, 3)
            self.assertEqual(len(executor.actions), 3)

    def test_annotate_is_sent_to_overlay_not_executor(self):
        with tempfile.TemporaryDirectory() as td:
            class FakeOverlay:
                def __init__(self):
                    self.annotations = []
                    self.states = []
                    self.shown = 0
                    self.hidden = []
                    self.cleared = 0

                def annotate(self, action, **kwargs):
                    self.annotations.append((action, kwargs))
                    return True

                def state(self, **kwargs):
                    self.states.append(kwargs)
                    return True

                def show(self, timeout=None):
                    self.shown += 1
                    return None

                def clear(self, timeout=None):
                    self.cleared += 1
                    return True

                def hide(self, seq, timeout=None):
                    self.hidden.append(seq)

            overlay = FakeOverlay()
            brain = FakeBrain(
                [
                    env({"type": "annotate", "shape": "circle", "x": 12, "y": 34, "r": 20, "label": "aca", "ttl_ms": 900}),
                    DONE_ENV,
                ]
            )
            executor = FakeExecutor()
            sess, log = self._make(
                td, "señalá", brain, executor,
                frames=[frame("A", width=640, height=360), frame("B", width=640, height=360)],
                overlay_client=overlay,
            )
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(executor.actions, [])
            self.assertEqual(len(overlay.annotations), 1)
            ann, kwargs = overlay.annotations[0]
            self.assertEqual(ann["shape"], "circle")
            self.assertEqual(ann["x"], 12.0)
            self.assertEqual(ann["y"], 34.0)
            self.assertIsNone(kwargs.get("frame_width"))
            self.assertIsNone(kwargs.get("frame_height"))
            self.assertGreaterEqual(overlay.shown, 1)
            self.assertIn("annotate_overlay_sent", Path(log.path).read_text())
            self.assertIn(9999, overlay.hidden)
            self.assertGreaterEqual(overlay.cleared, 2)
            self.assertTrue(any(st.get("state") == "IDLE" for st in overlay.states))

    class _RecordingOverlay:
        def __init__(self):
            self.annotations = []
            self.states = []
            self.shown = 0
            self.hidden = []
            self.cleared = 0
            self.hide_ui_calls = 0

        def annotate(self, action, **kwargs):
            self.annotations.append((dict(action), dict(kwargs)))
            return True

        def state(self, **kwargs):
            self.states.append(kwargs)
            return True

        def show(self, timeout=None):
            self.shown += 1
            return None

        def clear(self, timeout=None):
            self.cleared += 1
            return True

        def hide(self, seq, timeout=None):
            self.hidden.append(seq)

        def hide_ui(self, timeout=None):
            self.hide_ui_calls += 1
            return True

    def _desktop_frame(self):
        f = frame("A", width=1280, height=720)
        f.orig_width = 1920
        f.orig_height = 1080
        f.output = "HDMI-A-1"
        f.output_rect = {"x": 0, "y": 0, "width": 1920, "height": 1080}
        return f

    def test_dry_run_never_executes_confirms_or_loops_and_annotates(self):
        with tempfile.TemporaryDirectory() as td:
            overlay = self._RecordingOverlay()
            confirm_calls = []
            brain = FakeBrain([
                env(
                    {"type": "click", "x": 640, "y": 360},
                    {"type": "type_text", "text": "Javier"},
                    {"type": "press_key", "keys": "Return"},
                )
            ])
            executor = FakeExecutor()
            sess, log = self._make(
                td, "escribí Javier", brain, executor,
                frames=[self._desktop_frame()],
                overlay_client=overlay,
                confirm_cb=lambda *a, **k: confirm_calls.append((a, k)) or True,
                mode="dry-run",
            )
            states = []
            sess.on_state = lambda s, info: states.append((s, info))
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(sess.reason, "dry_run_done")
            self.assertEqual(executor.actions, [])
            self.assertEqual(sess.actions_executed, 0)
            self.assertEqual(confirm_calls, [])
            self.assertEqual(len(brain.calls), 1)
            # scaled annotation circle for click (640,360)->(960,540)
            circles = [a for a, _ in overlay.annotations if a.get("shape") == "circle"]
            self.assertTrue(circles)
            self.assertAlmostEqual(circles[0]["x"], 960.0)
            self.assertAlmostEqual(circles[0]["y"], 540.0)
            texts = [a for a, _ in overlay.annotations if a.get("shape") == "text"]
            self.assertTrue(texts)
            self.assertTrue(any("Javier" in a.get("label", "") for a in texts))
            self.assertTrue(any("Return" in a.get("label", "") for a in texts))
            # all annotations already desktop pixels -> no frame scaling kwargs
            self.assertTrue(all(kw.get("frame_width") is None for _, kw in overlay.annotations))
            raw = Path(log.path).read_text()
            self.assertIn('"run_mode": "dry-run"', raw)
            self.assertNotIn("Javier", raw)  # metadata-only log: no typed text
            self.assertTrue(any(info.get("run_mode") == "dry-run" for _, info in states))
            self.assertTrue(any(st.get("run_mode") == "dry-run" for st in overlay.states))
            # preview never calls clear/hide: annotations stay until TTL/stop.
            self.assertEqual(overlay.cleared, 0)
            self.assertEqual(overlay.hidden, [])
            self.assertGreaterEqual(overlay.hide_ui_calls, 1)

    def test_guide_marks_sensitive_as_requires_confirm_without_confirm_or_exec(self):
        with tempfile.TemporaryDirectory() as td:
            overlay = self._RecordingOverlay()
            confirm_calls = []
            brain = FakeBrain([
                env({"type": "click", "x": 100, "y": 200})
            ])
            executor = FakeExecutor()
            sess, log = self._make(
                td, "enviar", brain, executor,
                frames=[self._desktop_frame()],
                overlay_client=overlay,
                confirm_cb=lambda *a, **k: confirm_calls.append((a, k)) or True,
                window={"app_id": "browser", "window_title": "Enviar mensaje", "window_id": "w1"},
                mode="guide",
            )
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(sess.reason, "guide_done")
            self.assertEqual(executor.actions, [])
            self.assertEqual(confirm_calls, [])
            self.assertEqual(len(brain.calls), 1)
            raw = Path(log.path).read_text()
            self.assertIn('"status": "preview_requires_confirm"', raw)
            labels = [a.get("label", "") for a, _ in overlay.annotations]
            self.assertTrue(any("confirmación" in lab for lab in labels))
            self.assertTrue(any("Guía" in str(st.get("say", "")) or "requeriría" in str(st.get("say", "")) for st in overlay.states))
            self.assertEqual(overlay.cleared, 0)
            self.assertEqual(overlay.hidden, [])
            self.assertGreaterEqual(overlay.hide_ui_calls, 1)

    def test_app_note_injected_only_for_matching_app_and_not_logged(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "cfg"
            (cfg / "qviendo").mkdir(parents=True)
            note = "SECRET_APP_NOTE_HINT_XYZ"
            (cfg / "qviendo" / "apps.json").write_text(
                json.dumps({"browser": note, "firefox*": "prefix note"}), encoding="utf-8"
            )
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(cfg)}):
                overlay = self._RecordingOverlay()
                brain = FakeBrain([DONE_ENV])
                sess, log = self._make(
                    td, "x", brain, FakeExecutor(),
                    frames=[frame("A")],
                    window={"app_id": "browser", "window_title": "Ventana", "window_id": "w1"},
                    overlay_client=overlay,
                )
                self.assertEqual(sess.run(), "DONE")
                self.assertEqual(brain.calls[0].state.get("app_note"), note)
                self.assertNotIn(note, Path(log.path).read_text())
                self.assertNotIn(note, json.dumps(overlay.states))
                if hasattr(overlay.states[-1], "get"):
                    pass
                # mismatch: no note key
                brain2 = FakeBrain([DONE_ENV])
                sess2, _ = self._make(
                    td, "x", brain2, FakeExecutor(),
                    frames=[frame("B")],
                    window={"app_id": "otherapp", "window_title": "Ventana", "window_id": "w2"},
                )
                self.assertEqual(sess2.run(), "DONE")
                self.assertNotIn("app_note", brain2.calls[0].state)

    def test_hide_overlay_end_keeps_annotations_only_in_preview_and_stop_clears(self):
        with tempfile.TemporaryDirectory() as td:
            overlay = self._RecordingOverlay()
            sess, _ = self._make(td, "x", FakeBrain([DONE_ENV]), FakeExecutor(), overlay_client=overlay)
            sess.mode = "dry-run"
            sess._hide_overlay_end(keep_annotations=True)
            self.assertEqual(overlay.cleared, 0)
            self.assertEqual(overlay.hidden, [])
            self.assertEqual(overlay.hide_ui_calls, 1)
            self.assertEqual(overlay.states[-1]["state"], "IDLE")
            # explicit/stop cleanup clears and hides everything
            sess._hide_overlay_end(keep_annotations=False)
            self.assertEqual(overlay.cleared, 1)
            self.assertIn(9999, overlay.hidden)
            # stop() path also clears annotations
            before = overlay.cleared
            sess.stop("test")
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and overlay.cleared == before:
                time.sleep(0.01)
            self.assertGreater(overlay.cleared, before)

    def test_open_app_executes_locally_not_through_cul_executor(self):
        with tempfile.TemporaryDirectory() as td:
            brain = FakeBrain([
                env({"type": "open_app", "name": "heroic"}),
                DONE_ENV,
            ])
            executor = FakeExecutor()
            sess, log = self._make(td, "abrí Heroic", brain, executor)
            with mock.patch("qviendo.local_actions.launch_app", return_value={"ok": True, "desktop_id": "heroic"}) as launch:
                final = sess.run()
            self.assertEqual(final, "DONE")
            launch.assert_called_once_with("heroic")
            self.assertEqual(executor.actions, [])
            self.assertEqual(sess.actions_executed, 1)
            raw = Path(log.path).read_text()
            self.assertIn('"type": "open_app"', raw)
            self.assertIn('"status": "executed"', raw)
            self.assertNotIn("heroic", raw)  # metadata-only log: action name not persisted

    def test_open_app_failure_logs_executor_error_without_crashing(self):
        with tempfile.TemporaryDirectory() as td:
            brain = FakeBrain([
                env({"type": "open_app", "name": "noexiste"}),
                DONE_ENV,
            ])
            executor = FakeExecutor()
            sess, log = self._make(td, "abrí", brain, executor)
            with mock.patch("qviendo.local_actions.launch_app", return_value={"ok": False, "error": "aplicación .desktop no encontrada"}):
                final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(executor.actions, [])
            self.assertIn("executor_error", Path(log.path).read_text())

    def test_annotate_action_is_scaled_to_desktop_with_offset(self):
        with tempfile.TemporaryDirectory() as td:
            overlay = self._RecordingOverlay()
            brain = FakeBrain([
                env({"type": "annotate", "shape": "circle", "x": 640, "y": 360, "r": 20, "label": "aca", "ttl_ms": 900}),
                DONE_ENV,
            ])
            f = self._desktop_frame()
            f.output = "DP-3"
            f.output_rect = {"x": 1920, "y": 0, "width": 1920, "height": 1080}
            sess, _ = self._make(
                td, "señalá", brain, FakeExecutor(),
                frames=[f], overlay_client=overlay,
            )
            self.assertEqual(sess.run(), "DONE")
            ann, kwargs = overlay.annotations[0]
            self.assertAlmostEqual(ann["x"], 2880.0)
            self.assertAlmostEqual(ann["y"], 540.0)
            self.assertAlmostEqual(ann["r"], 30.0)
            self.assertIsNone(kwargs.get("frame_width"))

    def test_scale_action_coordinates_from_frame_to_desktop(self):
        f = frame("A", width=1280, height=720)
        f.orig_width = 1920
        f.orig_height = 1080
        click = SessionController._scale_action_to_desktop({"type": "click", "x": 640, "y": 360}, f)
        self.assertAlmostEqual(click["x"], 960.0)
        self.assertAlmostEqual(click["y"], 540.0)
        scroll = SessionController._scale_action_to_desktop({"type": "scroll", "x": 100, "y": 50, "direction": "down", "amount": 2}, f)
        self.assertAlmostEqual(scroll["x"], 150.0)
        self.assertAlmostEqual(scroll["y"], 75.0)
        drag = SessionController._scale_action_to_desktop({"type": "drag", "from": [10, 20], "to": [30, 40]}, f)
        self.assertAlmostEqual(drag["from"][0], 15.0)
        self.assertAlmostEqual(drag["to"][1], 60.0)
        same = {"type": "click", "x": 10, "y": 20}
        self.assertIs(SessionController._scale_action_to_desktop(same, frame("B", 640, 360)), same)

    def test_scale_action_maps_frame_to_output_and_adds_global_offset(self):
        f = frame("A", width=1280, height=720)
        f.orig_width = 1920
        f.orig_height = 1080
        f.output = "HDMI-A-1"
        f.output_rect = {"x": 0, "y": 0, "width": 1920, "height": 1080}
        click = SessionController._scale_action_to_desktop({"type": "click", "x": 640, "y": 360}, f)
        self.assertAlmostEqual(click["x"], 960.0)
        self.assertAlmostEqual(click["y"], 540.0)

        f.output = "DP-3"
        f.output_rect = {"x": 1920, "y": 0, "width": 1920, "height": 1080}
        click = SessionController._scale_action_to_desktop({"type": "click", "x": 640, "y": 360}, f)
        self.assertAlmostEqual(click["x"], 2880.0)
        self.assertAlmostEqual(click["y"], 540.0)

        f.output_rect = {"x": 0, "y": 1080, "width": 1920, "height": 1080}
        scroll = SessionController._scale_action_to_desktop(
            {"type": "scroll", "x": 100, "y": 50, "direction": "down", "amount": 2}, f
        )
        self.assertAlmostEqual(scroll["x"], 150.0)
        self.assertAlmostEqual(scroll["y"], 1155.0)
        drag = SessionController._scale_action_to_desktop(
            {"type": "drag", "from": [10, 20], "to": [30, 40]}, f
        )
        self.assertAlmostEqual(drag["from"][0], 15.0)
        self.assertAlmostEqual(drag["from"][1], 1110.0)
        self.assertAlmostEqual(drag["to"][0], 45.0)
        self.assertAlmostEqual(drag["to"][1], 1140.0)

    def test_scale_action_fallback_when_no_output_uses_combined_frame(self):
        f = frame("A", width=1125, height=720)
        f.orig_width = 3000
        f.orig_height = 1920
        f.output = None
        f.output_rect = None
        click = SessionController._scale_action_to_desktop({"type": "click", "x": 100, "y": 100}, f)
        self.assertAlmostEqual(click["x"], 100 * (3000 / 1125))
        self.assertAlmostEqual(click["y"], 100 * (1920 / 720))
        same_text = {"type": "type_text", "text": "Javier"}
        self.assertIs(SessionController._scale_action_to_desktop(same_text, f), same_text)
        # non-finite output_rect falls back to orig frame scale without offset
        f.output_rect = {"x": float("nan"), "y": 0, "width": 1920, "height": 1080}
        click_nan = SessionController._scale_action_to_desktop({"type": "click", "x": 100, "y": 100}, f)
        self.assertAlmostEqual(click_nan["x"], 100 * (3000 / 1125))
        self.assertTrue(__import__("math").isfinite(click_nan["y"]))

    def test_brain_protocol_error_pauses_immediately(self):
        with tempfile.TemporaryDirectory() as td:
            brain = FakeBrain([BrainProtocolError("bad json"), env({"type": "done", "summary": "ok", "ok": True})])
            executor = FakeExecutor()
            limits = SessionLimits(max_consecutive_errors=3, no_progress_s=1000, max_duration_s=1000)
            sess, log = self._make(td, "x", brain, executor, frames=[frame("A")], limits=limits)
            final = sess.run()
            self.assertEqual(final, "PAUSED")
            self.assertEqual(sess.reason, "invalid_model_response")
            self.assertEqual(len(brain.calls), 1)
            raw = Path(log.path).read_text()
            self.assertIn("BrainProtocolError", raw)
            self.assertNotIn("bad json", raw)

    def test_model_call_limit_counts_repairs_via_total_delta(self):
        with tempfile.TemporaryDirectory() as td:
            class RepairBrain(FakeBrain):
                def __init__(self, items):
                    super().__init__(items)
                    self.total_model_calls = 0

                async def complete(self, request):
                    self.total_model_calls += 2  # model call + repair
                    return await super().complete(request)

            counter = {"n": 0}

            def capture_fn(seq):
                counter["n"] += 1
                return frame(f"F{counter['n']}")

            brain = RepairBrain(
                [
                    env({"type": "click", "x": 1, "y": 1}),
                    env({"type": "click", "x": 2, "y": 2}),
                ]
            )
            executor = FakeExecutor()
            limits = SessionLimits(max_model_calls=3, max_actions=100, no_progress_s=1000, max_duration_s=1000)
            sess, _ = self._make(td, "x", brain, executor, capture_fn=capture_fn, limits=limits)
            final = sess.run()
            self.assertEqual(final, "DONE")
            self.assertEqual(sess.reason, "limit_model_calls")
            self.assertEqual(sess.model_calls, 4)


if __name__ == "__main__":
    unittest.main()

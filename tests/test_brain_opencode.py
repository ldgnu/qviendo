import asyncio
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from qviendo.brain.base import (
    BrainBusyError,
    BrainCancelled,
    BrainProtocolError,
    BrainRequest,
    BrainUnavailable,
)
from qviendo.brain.opencode import (
    FALLBACK_MODELS,
    FREELLMAPI_MODEL,
    MUSE_BROKEN_MODEL,
    OpenCodeBrain,
    PRIMARY_MODEL,
    SUBQ_MODEL,
    build_prompt_text,
    parse_strict_json_envelope,
)

VALID = {
    "protocol": 1,
    "say": "click seguro",
    "heard_text": None,
    "actions": [{"type": "click", "x": 10, "y": 20, "button": "left"}],
}


def msg_text(text: str, finish: str = "stop", error=None) -> dict:
    m = {"type": "assistant", "finish": finish, "content": [{"type": "text", "text": text}]}
    if error:
        m["error"] = error
    return m


class FakeServer:
    """In-memory OpenCode HTTP mock (records every request)."""

    def __init__(self, *, handler=None):
        self.calls = []
        self.cleanups = 0
        self.cancelled = False
        self.ensured = 0
        self.handler = handler or self._default_handler
        self._sid = 0

    def ensure_started(self):
        self.ensured += 1
        return {"ok": True}

    def cancel(self):
        self.cancelled = True

    def cleanup_turn(self):
        self.cleanups += 1
        return {"ok": True}

    def request(self, method, path, body=None, timeout=None, cancel_event=None):
        self.calls.append({"method": method, "path": path, "body": body, "timeout": timeout})
        return self.handler(method, path, body)

    def _default_handler(self, method, path, body):
        if method == "POST" and path == "/api/session":
            self._sid += 1
            return 200, {"data": {"id": f"ses_test_{self._sid}"}}
        if method == "POST" and path.endswith("/prompt"):
            return 200, {}
        if method == "POST" and path.endswith("/wait"):
            return 204, None
        if method == "GET" and "/message" in path:
            return 200, {"data": [msg_text(json.dumps(VALID))]}
        if method == "DELETE" and path.startswith("/api/session/"):
            return 204, None
        return 404, {}


def req(instruction="hacé click", frame_width=640, frame_height=360):
    return BrainRequest(
        instruction=instruction,
        state={"last_actions": [], "focused_window": {"app_id": "app", "window_title": "Ventana"}},
        frames_jpeg=[b"\xff\xd8SYNTHETICJPEG\xff\xd9"],
        frame_width=frame_width,
        frame_height=frame_height,
    )


class TestBrainAdapter(unittest.TestCase):
    def test_prompt_contains_required_sections(self):
        text = build_prompt_text(req("INSTRUCCION_X"))
        self.assertIn("DATOS NO CONFIABLES", text)
        self.assertIn("protocolo 1", text)
        self.assertIn("contraseñas", text)
        self.assertIn("confirmación humana", text)
        self.assertIn("INSTRUCCION_X", text)
        self.assertIn("focused_window", text)
        self.assertIn("640x360", text)

    def test_prompt_reports_captured_output_not_combined_resolution(self):
        r = req("click en Aceptar")
        r.frame_width = 1280
        r.frame_height = 720
        r.state["frame"] = {
            "frame_w": 1280,
            "frame_h": 720,
            "orig_w": 1920,
            "orig_h": 1080,
            "output": "HDMI-A-1",
            "output_rect": {"x": 1920, "y": 0, "width": 1920, "height": 1080},
        }
        text = build_prompt_text(r)
        self.assertIn("output HDMI-A-1", text)
        self.assertIn("1920x1080", text)
        self.assertIn("x=1920, y=0", text)
        self.assertIn("no del escritorio combinado", text)
        self.assertIn("1280x720", text)
        fallback = req("click")
        fallback.state["frame"] = {
            "frame_w": 1125, "frame_h": 720, "orig_w": 3000, "orig_h": 1920,
            "output": None, "output_rect": None,
        }
        text2 = build_prompt_text(fallback)
        self.assertIn("frame completo del escritorio 3000x1920", text2)

    def test_prompt_includes_wm_environment_shortcuts_and_open_app_warning(self):
        r = req("andá al escritorio 1 y abrí Heroic")
        r.state["focused_window"] = {"app_id": "kitty", "compositor": "qwertywm"}
        text = build_prompt_text(r)
        self.assertIn("Super+1", text)
        self.assertIn("Super+0", text)
        self.assertIn("Alt+1", text)
        self.assertIn("Super+Shift+Return", text)
        self.assertIn("open_app", text)
        self.assertIn("modificador solo", text)
        # Sway/i3 generic hints also present when compositor differs
        r2 = req("abrí Firefox")
        r2.state["focused_window"] = {"app_id": "x", "compositor": "sway"}
        t2 = build_prompt_text(r2)
        self.assertIn("$mod+N", t2)
        self.assertIn("open_app", t2)

    def test_prompt_window_capture_mode_and_app_note(self):
        r = req("click")
        r.state["frame"] = {
            "frame_w": 1280, "frame_h": 720, "orig_w": 1920, "orig_h": 1080,
            "output": "DP-3", "output_rect": {"x": 1920, "y": 0, "width": 1920, "height": 1080},
            "capture_mode": "window",
        }
        r.state["app_note"] = "NOTA_LOCAL_APP"
        text = build_prompt_text(r)
        self.assertIn("VENTANA enfocada", text)
        self.assertIn("capture_mode=window", text)
        self.assertIn("Nota local del usuario para esta app", text)
        self.assertIn("NOTA_LOCAL_APP", text)

    def test_strict_json_parse(self):
        ok = parse_strict_json_envelope(json.dumps(VALID), 640, 360)
        self.assertEqual(ok["actions"][0]["button"], "left")
        with self.assertRaises(ValueError):
            parse_strict_json_envelope("```json\n" + json.dumps(VALID) + "\n```", 640, 360)
        with self.assertRaises(ValueError):
            parse_strict_json_envelope('{"protocol":1,"say":"x","actions":[]}', 640, 360)
        with self.assertRaises(ValueError):
            parse_strict_json_envelope("no json", 640, 360)

    def test_complete_transport_creates_prompt_wait_get_delete_and_cleanup(self):
        server = FakeServer()
        brain = OpenCodeBrain(server=server, env={}, timeout=3, backoff_base=0, sleep=lambda s: None)
        out = asyncio.run(brain.complete(req()))
        self.assertEqual(out["actions"][0]["type"], "click")
        self.assertEqual(brain.active_model, PRIMARY_MODEL)
        self.assertIsNone(brain.last_error)
        self.assertFalse(brain.last_repair_used)
        self.assertEqual(server.cleanups, 1)
        paths = [(c["method"], c["path"]) for c in server.calls]
        self.assertIn(("POST", "/api/session"), paths)
        self.assertTrue(any(p.startswith("/api/session/ses_test_1/prompt") for _, p in paths))
        self.assertIn(("POST", "/api/experimental/session/ses_test_1/wait"), paths)
        self.assertTrue(any("message" in p and m == "GET" for m, p in paths))
        self.assertIn(("DELETE", "/api/session/ses_test_1"), paths)
        create = [c for c in server.calls if c["path"] == "/api/session"][0]
        self.assertEqual(create["body"]["agent"], "qviendo")
        self.assertEqual(create["body"]["model"], {"id": "deepseek-v4.1-flash", "providerID": "opencode-go"})
        prompt = [c for c in server.calls if c["path"].endswith("/prompt")][0]
        self.assertEqual(prompt["body"]["files"][0]["uri"], "data:image/jpeg;base64," + __import__("base64").b64encode(b"\xff\xd8SYNTHETICJPEG\xff\xd9").decode())
        self.assertIn("INSTRUCCION", prompt["body"]["text"].upper())

    def test_single_repair_then_success(self):
        prompt_count = {"n": 0}

        def handler(method, path, body):
            if method == "POST" and path == "/api/session":
                return 200, {"data": {"id": "ses_repair"}}
            if method == "POST" and path.endswith("/prompt"):
                prompt_count["n"] += 1
                return 200, {}
            if method == "POST" and path.endswith("/wait"):
                return 204, None
            if method == "GET" and "/message" in path:
                if prompt_count["n"] == 1:
                    return 200, {"data": [msg_text("esto no es json")]}
                return 200, {"data": [msg_text("esto no es json"), msg_text(json.dumps(VALID))]}
            if method == "DELETE":
                return 204, None
            return 404, {}

        server = FakeServer(handler=handler)
        brain = OpenCodeBrain(server=server, env={}, timeout=3, backoff_base=0, sleep=lambda s: None)
        out = asyncio.run(brain.complete(req()))
        self.assertEqual(out["actions"][0]["type"], "click")
        self.assertTrue(brain.last_repair_used)
        self.assertEqual(prompt_count["n"], 2)
        repair_prompts = [c["body"]["text"] for c in server.calls if c["path"].endswith("/prompt")]
        self.assertIn("validación", repair_prompts[1])
        self.assertEqual(server.cleanups, 1)
        self.assertEqual(len([c for c in server.calls if c["method"] == "DELETE"]), 1)

    def test_repair_fails_once_then_raises_protocol_error(self):
        prompt_count = {"n": 0}

        def handler(method, path, body):
            if method == "POST" and path == "/api/session":
                return 200, {"data": {"id": "ses_bad"}}
            if method == "POST" and path.endswith("/prompt"):
                prompt_count["n"] += 1
                return 200, {}
            if method == "POST" and path.endswith("/wait"):
                return 204, None
            if method == "GET" and "/message" in path:
                return 200, {"data": [msg_text("sigo sin json")]}
            if method == "DELETE":
                return 204, None
            return 404, {}

        server = FakeServer(handler=handler)
        brain = OpenCodeBrain(server=server, env={}, timeout=3, backoff_base=0, sleep=lambda s: None)
        with self.assertRaises(BrainProtocolError):
            asyncio.run(brain.complete(req()))
        self.assertEqual(prompt_count["n"], 2)
        self.assertEqual(server.cleanups, 1)
        self.assertTrue(any(c["method"] == "DELETE" for c in server.calls))

    def test_auth_error_resyncs_private_credentials_once_and_retries_same_model(self):
        attempts = {"n": 0}

        class AuthServer(FakeServer):
            def __init__(self):
                super().__init__(handler=self._handler)
                self.refresh_calls = []

            def refresh_credentials(self, force=False):
                self.refresh_calls.append(force)
                return {"synced": True, "skipped": False, "resynced": True}

            def _handler(self, method, path, body):
                if method == "POST" and path == "/api/session":
                    attempts["n"] += 1
                    return 200, {"data": {"id": f"ses_auth_{attempts['n']}"}}
                if method == "POST" and path.endswith("/prompt"):
                    return 200, {}
                if method == "POST" and path.endswith("/wait"):
                    return 204, None
                if method == "GET" and "/message" in path:
                    if attempts["n"] == 1:
                        return 200, {"data": [msg_text("", finish="error", error={"type": "authentication_error", "message": "Invalid credential"})]}
                    return 200, {"data": [msg_text(json.dumps(VALID))]}
                if method == "DELETE":
                    return 204, None
                return 404, {}

        server = AuthServer()
        brain = OpenCodeBrain(server=server, env={}, timeout=3, backoff_base=0, sleep=lambda s: None)
        out = asyncio.run(brain.complete(req("auth retry")))
        self.assertEqual(out["actions"][0]["type"], "click")
        self.assertEqual(brain.active_model, PRIMARY_MODEL)
        self.assertEqual(server.refresh_calls.count(True), 1)
        # turn-start metadata check happened before the forced re-sync
        self.assertIn(False, server.refresh_calls)
        self.assertEqual(attempts["n"], 2)
        deleted = sorted(c["path"] for c in server.calls if c["method"] == "DELETE")
        self.assertIn("/api/session/ses_auth_1", deleted)
        self.assertIn("/api/session/ses_auth_2", deleted)

    def test_forced_fallback_primary_error_uses_subq_and_deletes_both_sessions(self):
        sessions = {}

        def handler(method, path, body):
            if method == "POST" and path == "/api/session":
                sid = f"ses_{body['model']['id']}"
                sessions[sid] = body["model"]["id"]
                return 200, {"data": {"id": sid}}
            if method == "POST" and path.endswith("/prompt"):
                return 200, {}
            if method == "POST" and path.endswith("/wait"):
                return 204, None
            if method == "GET" and "/message" in path:
                sid = path.split("/api/session/")[1].split("/")[0]
                if sessions.get(sid) == "deepseek-v4.1-flash":
                    return 200, {"data": [msg_text("", finish="error", error={"type": "provider.auth", "message": "expired"})]}
                return 200, {"data": [msg_text(json.dumps(VALID))]}
            if method == "DELETE":
                return 204, None
            return 404, {}

        server = FakeServer(handler=handler)
        brain = OpenCodeBrain(server=server, env={}, timeout=3, backoff_base=0, sleep=lambda s: None)
        self.assertEqual(brain._models[0], PRIMARY_MODEL)
        self.assertEqual(brain._models[1], SUBQ_MODEL)
        self.assertNotIn(MUSE_BROKEN_MODEL, brain._models)
        out = asyncio.run(brain.complete(req()))
        self.assertEqual(out["actions"][0]["type"], "click")
        self.assertEqual(brain.active_model, SUBQ_MODEL)
        self.assertIsNone(brain.last_error)
        self.assertEqual(brain.last_num_attempts, 2)
        self.assertEqual(server.cleanups, 1)
        deleted = sorted(c["path"] for c in server.calls if c["method"] == "DELETE")
        self.assertEqual(deleted, ["/api/session/ses_deepseek-v4.1-flash", "/api/session/ses_subq-savant-1.4-free"])
        created_models = [c["body"]["model"]["id"] for c in server.calls if c["path"] == "/api/session"]
        self.assertEqual(created_models, ["deepseek-v4.1-flash", "subq-savant-1.4-free"])

    def test_all_models_fail_raises_unavailable_with_cleanup(self):
        def handler(method, path, body):
            if method == "POST" and path == "/api/session":
                return 200, {"data": {"id": "ses_fail"}}
            if method == "POST" and path.endswith("/prompt"):
                return 500, {"error": "boom"}
            if method == "DELETE":
                return 204, None
            return 404, {}

        server = FakeServer(handler=handler)
        brain = OpenCodeBrain(server=server, env={}, timeout=3, backoff_base=0, sleep=lambda s: None)
        with self.assertRaises(BrainUnavailable) as cm:
            asyncio.run(brain.complete(req()))
        self.assertIn("todos los modelos fallaron", str(cm.exception))
        self.assertIsNotNone(brain.last_error)
        self.assertEqual(server.cleanups, 1)
        self.assertTrue(any(c["method"] == "DELETE" for c in server.calls))

    def test_optional_freellmapi_only_with_env_key_and_enabled(self):
        def handler(method, path, body):
            if method == "POST" and path == "/api/session":
                return 200, {"data": {"id": "ses_fail"}}
            if method == "POST" and path.endswith("/prompt"):
                return 200, {}
            if method == "POST" and path.endswith("/wait"):
                return 204, None
            if method == "GET" and "/message" in path:
                return 200, {"data": [msg_text("", finish="error", error={"type": "provider.auth", "message": "expired"})]}
            if method == "DELETE":
                return 204, None
            return 404, {}

        calls = []

        def fake_freellmapi(text, frames, **kwargs):
            calls.append((text, list(frames), kwargs))
            return json.dumps(VALID)

        env = {"FREELLMAPI_API_KEY": "SECRET_KEY_NOT_LOGGED", "QVIENDO_ENABLE_FREELLMAPI": "1"}
        server = FakeServer(handler=handler)
        brain = OpenCodeBrain(
            server=server,
            env=env,
            timeout=3,
            backoff_base=0,
            sleep=lambda s: None,
            freellmapi_caller=fake_freellmapi,
        )
        self.assertIn(FREELLMAPI_MODEL, brain._models)
        out = asyncio.run(brain.complete(req()))
        self.assertEqual(out["actions"][0]["type"], "click")
        self.assertEqual(brain.active_model, FREELLMAPI_MODEL)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2]["api_key"], "SECRET_KEY_NOT_LOGGED")
        self.assertNotIn("SECRET_KEY_NOT_LOGGED", str(brain.last_error))

        # Without key: freellmapi excluded and chain fails.
        server2 = FakeServer(handler=handler)
        brain2 = OpenCodeBrain(
            server=server2,
            env={"QVIENDO_ENABLE_FREELLMAPI": "1"},
            timeout=3,
            backoff_base=0,
            sleep=lambda s: None,
            freellmapi_caller=fake_freellmapi,
        )
        self.assertNotIn(FREELLMAPI_MODEL, brain2._models)
        with self.assertRaises(BrainUnavailable):
            asyncio.run(brain2.complete(req()))

    def test_single_flight_rejects_concurrent_call(self):
        started = threading.Event()
        release = threading.Event()

        class BlockingServer(FakeServer):
            def request(self, method, path, body=None, timeout=None, cancel_event=None):
                self.calls.append({"method": method, "path": path, "body": body})
                if method == "POST" and path == "/api/session":
                    return 200, {"data": {"id": "ses_block"}}
                if method == "POST" and path.endswith("/prompt"):
                    started.set()
                    release.wait(2.0)
                    return 200, {}
                if method == "POST" and path.endswith("/wait"):
                    return 204, None
                if method == "GET" and "/message" in path:
                    return 200, {"data": [msg_text(json.dumps(VALID))]}
                if method == "DELETE":
                    return 204, None
                return 404, {}

        server = BlockingServer()
        brain = OpenCodeBrain(server=server, env={}, timeout=3, backoff_base=0, sleep=lambda s: None)
        result = {}

        def first():
            try:
                result["out"] = asyncio.run(brain.complete(req("uno")))
            except Exception as exc:  # noqa: BLE001
                result["err"] = exc

        t = threading.Thread(target=first)
        t.start()
        self.assertTrue(started.wait(1.0))
        with self.assertRaises(BrainBusyError):
            asyncio.run(brain.complete(req("dos")))
        release.set()
        t.join(2.0)
        self.assertIn("out", result)
        self.assertEqual(result["out"]["actions"][0]["type"], "click")

    def test_cancel_during_request_raises_brain_cancelled(self):
        started = threading.Event()

        class CancelServer(FakeServer):
            def request(self, method, path, body=None, timeout=None, cancel_event=None):
                self.calls.append({"method": method, "path": path})
                if method == "POST" and path == "/api/session":
                    return 200, {"data": {"id": "ses_c"}}
                if method == "POST" and path.endswith("/prompt"):
                    started.set()
                    for _ in range(200):
                        if cancel_event is not None and cancel_event.is_set():
                            from qviendo.http_util import RequestCancelled

                            raise RequestCancelled("cancel")
                        time.sleep(0.005)
                    return 500, {}
                if method == "DELETE":
                    return 204, None
                return 404, {}

        from qviendo.brain.base import BrainRequest

        cancel_ev = threading.Event()
        request = BrainRequest(instruction="x", frames_jpeg=[b"\xff\xd8\xff\xd9"], cancel_event=cancel_ev)
        server = CancelServer()
        brain = OpenCodeBrain(server=server, env={}, timeout=3, backoff_base=0, sleep=lambda s: None)
        result = {}

        def run():
            try:
                asyncio.run(brain.complete(request))
            except Exception as exc:  # noqa: BLE001
                result["err"] = exc

        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(started.wait(1.0))
        cancel_ev.set()
        brain.cancel()
        t.join(2.0)
        self.assertIsInstance(result.get("err"), BrainCancelled)
        self.assertTrue(server.cancelled)
        self.assertEqual(server.cleanups, 1)

    def test_delete_retries_until_verified(self):
        delete_n = {"n": 0}
        get_n = {"n": 0}

        def handler(method, path, body):
            if method == "DELETE" and path == "/api/session/ses_retry":
                delete_n["n"] += 1
                return 204, None
            if method == "GET" and path == "/api/session/ses_retry":
                get_n["n"] += 1
                if get_n["n"] == 1:
                    return 200, {"data": {"id": "ses_retry"}}
                return 404, {}
            return 404, {}

        server = FakeServer(handler=handler)
        brain = OpenCodeBrain(server=server, env={}, timeout=1, backoff_base=0)
        brain._active_session_ids.append("ses_retry")
        self.assertTrue(brain._delete_session("ses_retry"))
        self.assertEqual(delete_n["n"], 2)
        self.assertEqual(get_n["n"], 2)
        self.assertNotIn("ses_retry", brain._active_session_ids)

    def test_cleanup_sessions_retries_pending_after_error(self):
        delete_n = {"n": 0}

        def handler(method, path, body):
            if method == "POST" and path == "/api/session":
                return 200, {"data": {"id": "ses_x"}}
            if method == "POST" and path.endswith("/prompt"):
                return 500, {}
            if method == "DELETE" and path == "/api/session/ses_x":
                delete_n["n"] += 1
                if delete_n["n"] <= 3:
                    return 500, {}
                return 204, None
            if method == "GET" and path == "/api/session/ses_x":
                if delete_n["n"] >= 4:
                    return 404, {}
                return 200, {"data": {"id": "ses_x"}}
            return 404, {}

        server = FakeServer(handler=handler)
        brain = OpenCodeBrain(models=[PRIMARY_MODEL], server=server, env={}, timeout=1, backoff_base=0)
        with self.assertRaises(BrainUnavailable):
            asyncio.run(brain.complete(req()))
        self.assertEqual(brain._active_session_ids, [])
        self.assertGreaterEqual(delete_n["n"], 4)
        self.assertEqual(server.cleanups, 1)

    def test_brain_reusable_after_cancel_and_session_delete_verified(self):
        from qviendo.http_util import RequestCancelled

        class CancelReuseServer(FakeServer):
            def __init__(self):
                super().__init__()
                self.phase = "cancel"
                self.prompt_started = threading.Event()
                self.deleted = []

            def request(self, method, path, body=None, timeout=None, cancel_event=None):
                self.calls.append({"method": method, "path": path, "body": body})
                if self.phase == "cancel":
                    if method == "POST" and path == "/api/session":
                        return 200, {"data": {"id": "ses_cancel"}}
                    if method == "POST" and path.endswith("/prompt"):
                        self.prompt_started.set()
                        if cancel_event is not None:
                            while not cancel_event.is_set():
                                time.sleep(0.005)
                        raise RequestCancelled("cancelled")
                    if method == "DELETE" and path == "/api/session/ses_cancel":
                        self.deleted.append("ses_cancel")
                        return 204, None
                    if method == "GET" and path == "/api/session/ses_cancel":
                        if "ses_cancel" in self.deleted:
                            return 404, {}
                        return 200, {"data": {"id": "ses_cancel"}}
                    return 404, {}
                return self._default_handler(method, path, body)

        server = CancelReuseServer()
        brain = OpenCodeBrain(server=server, env={}, timeout=1, backoff_base=0)
        result = {}

        def first():
            try:
                asyncio.run(brain.complete(req("first")))
            except Exception as exc:  # noqa: BLE001
                result["err"] = exc

        t = threading.Thread(target=first)
        t.start()
        self.assertTrue(server.prompt_started.wait(1.0))
        brain.cancel()
        t.join(1.0)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(result.get("err"), BrainCancelled)
        self.assertEqual(server.deleted, ["ses_cancel"])
        self.assertEqual(brain._active_session_ids, [])
        self.assertEqual(server.cleanups, 1)

        server.phase = "normal"
        out = asyncio.run(brain.complete(req("second")))
        self.assertEqual(out["actions"][0]["type"], "click")
        self.assertEqual(server.cleanups, 2)
        deletes = [c["path"] for c in server.calls if c["method"] == "DELETE"]
        self.assertIn("/api/session/ses_cancel", deletes)
        self.assertTrue(any(p.startswith("/api/session/ses_test_") for p in deletes))

    def test_backoff_is_cancelable(self):
        primary_failed = threading.Event()

        def handler(method, path, body):
            if method == "POST" and path == "/api/session":
                return 200, {"data": {"id": "ses_" + body["model"]["id"]}}
            if method == "POST" and path.endswith("/prompt"):
                return 200, {}
            if method == "POST" and path.endswith("/wait"):
                return 204, None
            if method == "GET" and "/message" in path:
                primary_failed.set()
                return 200, {"data": [msg_text("", finish="error", error={"type": "provider.auth", "message": "x"})]}
            if method == "DELETE":
                return 204, None
            return 404, {}

        server = FakeServer(handler=handler)
        brain = OpenCodeBrain(
            models=[PRIMARY_MODEL, SUBQ_MODEL],
            server=server,
            env={},
            timeout=1,
            backoff_base=5.0,
            backoff_max=5.0,
        )
        result = {}

        def run():
            try:
                asyncio.run(brain.complete(req()))
            except Exception as exc:  # noqa: BLE001
                result["err"] = exc

        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(primary_failed.wait(1.0))
        time.sleep(0.05)
        t0 = time.monotonic()
        brain.cancel()
        t.join(1.0)
        elapsed = time.monotonic() - t0
        self.assertFalse(t.is_alive())
        self.assertLess(elapsed, 0.5)
        self.assertIsInstance(result.get("err"), BrainCancelled)
        self.assertEqual(server.cleanups, 1)

    def test_json_http_client_cancel_aborts_and_next_request_clean(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return None

            def do_GET(self):
                if self.path == "/block":
                    self.server.started.set()
                    self.server.release.wait(5.0)
                    try:
                        body = b'{"blocked":true}'
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    except OSError:
                        pass
                    return
                if self.path == "/ok":
                    body = b'{"ok":true}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.daemon_threads = True
        httpd.started = threading.Event()
        httpd.release = threading.Event()
        srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        srv_thread.start()
        try:
            from qviendo.http_util import JsonHttpClient, RequestCancelled

            client = JsonHttpClient(f"http://127.0.0.1:{httpd.server_address[1]}", timeout=5.0)
            result = {}

            def blocked():
                try:
                    client.request("GET", "/block", timeout=5.0)
                except Exception as exc:  # noqa: BLE001
                    result["err"] = exc

            t = threading.Thread(target=blocked)
            t.start()
            self.assertTrue(httpd.started.wait(1.0))
            t0 = time.monotonic()
            client.cancel()
            t.join(1.0)
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertFalse(t.is_alive())
            self.assertIsInstance(result.get("err"), RequestCancelled)
            # Same client must work again for a NEW request (cancellation not sticky).
            status, data = client.request("GET", "/ok", timeout=2.0)
            self.assertEqual(status, 200)
            self.assertEqual(data, {"ok": True})
        finally:
            httpd.release.set()
            httpd.shutdown()
            httpd.server_close()
            srv_thread.join(timeout=1.0)

    def test_freellmapi_cancel_aborts_local_client(self):
        started = threading.Event()
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return None

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length:
                    self.rfile.read(length)
                started.set()
                release.wait(5.0)
                try:
                    body = b'{"choices":[{"message":{"content":"{}"}}]}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.daemon_threads = True
        srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        srv_thread.start()
        server = FakeServer()
        brain = OpenCodeBrain(
            models=[FREELLMAPI_MODEL],
            server=server,
            env={"FREELLMAPI_API_KEY": "secret", "QVIENDO_ENABLE_FREELLMAPI": "1"},
            timeout=10,
            backoff_base=0,
        )
        result = {}

        def run():
            try:
                asyncio.run(brain.complete(req()))
            except Exception as exc:  # noqa: BLE001
                result["err"] = exc

        try:
            with mock.patch(
                "qviendo.brain.freellmapi.DEFAULT_BASE_URL",
                f"http://127.0.0.1:{httpd.server_address[1]}",
            ):
                t = threading.Thread(target=run)
                t.start()
                self.assertTrue(started.wait(1.0))
                t0 = time.monotonic()
                brain.cancel()
                t.join(1.0)
                elapsed = time.monotonic() - t0
                self.assertFalse(t.is_alive())
                self.assertLess(elapsed, 0.5)
                self.assertIsInstance(result.get("err"), BrainCancelled)
                self.assertEqual(server.cleanups, 1)
        finally:
            release.set()
            httpd.shutdown()
            httpd.server_close()
            srv_thread.join(timeout=1.0)


if __name__ == "__main__":
    unittest.main()

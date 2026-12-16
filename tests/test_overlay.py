import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from qviendo.overlay import (
    AnnotationStore,
    OverlayClient,
    OverlayCommandServer,
    OverlayHandshakeError,
    OverlayUnavailable,
    apply_input_regions,
)


class TestOverlayProtocol(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.sock = Path(self.td.name) / "overlay.sock"
        self.state = {"hidden": False, "seqs": []}

    def tearDown(self):
        svc = getattr(self, "srv", None)
        if svc:
            svc.stop()
        self.td.cleanup()

    def start(self, hide_ok=True, show_ok=True):
        def hide(seq):
            if not hide_ok:
                return False
            self.state["hidden"] = True
            self.state["seqs"].append(seq)
            return True

        def show():
            if not show_ok:
                return False
            self.state["hidden"] = False
            return True

        self.srv = OverlayCommandServer(
            self.sock,
            on_hide=hide,
            on_show=show,
            on_status=lambda: {"hidden": self.state["hidden"], "seqs": list(self.state["seqs"])},
        )
        self.srv.prepare()
        self.srv.start()
        return self.srv

    def test_ping_hide_ack_show_status(self):
        self.start()
        client = OverlayClient(self.sock, timeout=1.0)
        self.assertTrue(client.ping())
        client.hide(5, timeout=1.0)
        self.assertTrue(self.state["hidden"])
        self.assertEqual(self.state["seqs"], [5])
        client.show(timeout=1.0)
        self.assertFalse(self.state["hidden"])
        raw = client._command("status")
        self.assertEqual(json.loads(raw), {"hidden": False, "seqs": [5]})
        self.assertTrue(client._command("bogus").startswith("ERR"))

    def test_hide_ack_not_received_raises(self):
        self.start(hide_ok=False)
        client = OverlayClient(self.sock, timeout=0.5)
        with self.assertRaises(OverlayHandshakeError):
            client.hide(9, timeout=0.5)

    def test_show_failure_raises(self):
        self.start(show_ok=False)
        client = OverlayClient(self.sock, timeout=0.5)
        with self.assertRaises(OverlayHandshakeError):
            client.show(timeout=0.5)

    def test_missing_socket_ping_false_and_hide_raises(self):
        client = OverlayClient(Path(self.td.name) / "nope.sock", timeout=0.2)
        self.assertFalse(client.ping())
        with self.assertRaises(OverlayHandshakeError):
            client.hide(1, timeout=0.2)

    def test_duplicate_server_rejected(self):
        self.start()
        dup = OverlayCommandServer(self.sock, on_hide=lambda s: True, on_show=lambda: True)
        with self.assertRaises(OverlayUnavailable):
            dup.prepare()

    def _start_full(self, confirm_handler):
        events = {"states": [], "notifies": [], "annotations": [], "cleared": 0}

        def hide(seq):
            self.state["hidden"] = True
            self.state["seqs"].append(seq)
            return True

        def show():
            self.state["hidden"] = False
            return True

        def on_confirm(cid, question, reason, proposed, timeout_s, cancel_event=None):
            events["confirm"] = {
                "id": cid, "question": question, "reason": reason,
                "proposed": proposed, "timeout_s": timeout_s,
            }
            return confirm_handler(cid, question, reason, proposed, timeout_s, cancel_event)

        self.srv = OverlayCommandServer(
            self.sock,
            on_hide=hide,
            on_show=show,
            on_status=lambda: {"hidden": self.state["hidden"]},
            on_confirm=on_confirm,
            on_notify=lambda kind: events["notifies"].append(kind) or True,
            on_state=lambda st: events["states"].append(dict(st)) or True,
            on_annotate=lambda payload: events["annotations"].append(dict(payload)) or True,
            on_clear=lambda: events.__setitem__("cleared", events["cleared"] + 1) or True,
        )
        self.srv.prepare()
        self.srv.start()
        self.events = events
        return self.srv

    def test_json_state_notify_annotate_clear_and_legacy_compat(self):
        self._start_full(lambda *a: "approve")
        client = OverlayClient(self.sock, timeout=1.0)
        self.assertTrue(client.state(state="THINKING", say="hola", active_model="m"))
        self.assertTrue(client.notify("paused_human"))
        self.assertTrue(client.annotate({"type": "annotate", "shape": "circle", "x": 5, "y": 6, "r": 10, "ttl_ms": 900}, frame_width=640, frame_height=360))
        self.assertTrue(client.clear())
        # legacy plain format still works alongside JSON
        client.hide(7, timeout=1.0)
        client.show(timeout=1.0)
        self.assertEqual(self.events["states"][0]["state"], "THINKING")
        self.assertEqual(self.events["notifies"], ["paused_human"])
        self.assertEqual(self.events["annotations"][0]["annotation"]["shape"], "circle")
        self.assertEqual(self.events["annotations"][0]["frame_width"], 640)
        self.assertEqual(self.events["cleared"], 1)
        self.assertEqual(self.state["seqs"], [7])

    def test_confirm_request_approve_deny_and_payload(self):
        self._start_full(
            lambda cid, q, r, p, t, cancel: "deny" if "deny" in q else "approve"
        )
        client = OverlayClient(self.sock, timeout=1.0)
        self.assertEqual(
            client.request_confirm("c1", "¿Enviar?", "sensitive", {"type": "click", "x": 1, "y": 2}, timeout=2.0),
            "approve",
        )
        self.assertEqual(
            client.request_confirm("c2", "deny please", "r", {"type": "click"}, timeout=2.0),
            "deny",
        )
        ev = self.events["confirm"]
        self.assertEqual(ev["id"], "c2")
        self.assertEqual(ev["question"], "deny please")
        self.assertEqual(ev["proposed"]["type"], "click")

    def test_confirm_timeout_and_cancel(self):
        def slow(cid, q, r, p, t, cancel_event):
            if cancel_event is not None:
                cancel_event.wait(2.0)
            return "timeout"

        self._start_full(slow)
        client = OverlayClient(self.sock, timeout=1.0)
        t0 = time.monotonic()
        self.assertEqual(client.request_confirm("c1", "?", "r", {}, timeout=0.15), "timeout")
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.6)
        # cancel_event cuts the wait in <=50 ms slices (returns deny without approval)
        cancel = threading.Event()
        threading.Timer(0.08, cancel.set).start()
        t0 = time.monotonic()
        self.assertEqual(
            client.request_confirm("c2", "?", "r", {}, timeout=5.0, cancel_event=cancel),
            "deny",
        )
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_annotation_store_ttl_logical(self):
        now = {"t": 10.0}
        store = AnnotationStore(clock=lambda: now["t"])
        store.add({"shape": "text", "x": 1, "y": 2, "label": "hola", "ttl_ms": 200})
        store.add({"shape": "circle", "x": 3, "y": 4, "r": 8, "ttl_ms": 1000})
        self.assertEqual(len(store.active()), 2)
        now["t"] = 10.25
        active = store.active()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["shape"], "circle")
        now["t"] = 11.5
        self.assertEqual(store.active(), [])
        store.add({"shape": "arrow", "x": 1, "y": 1, "to": [5, 5], "ttl_ms": 500})
        self.assertEqual(store.clear(), 1)
        self.assertEqual(store.count(), 0)

    def test_state_reply_ok_and_socket_sanitization(self):
        self._start_full(lambda *a: "approve")
        client = OverlayClient(self.sock, timeout=1.0)
        raw = client._command(
            json.dumps(
                {
                    "cmd": "state",
                    "state": "S" * 200,
                    "active_model": "M" * 300,
                    "reason": "R" * 900,
                    "say": "x" * 5000,
                    "instruction": "I" * 900,
                    "actions": 3,
                }
            )
        )
        self.assertEqual(json.loads(raw), {"reply": "ok"})
        st = self.events["states"][-1]
        self.assertEqual(len(st["state"]), 64)
        self.assertEqual(len(st["active_model"]), 200)
        self.assertEqual(len(st["reason"]), 500)
        self.assertEqual(len(st["say"]), 2000)
        self.assertEqual(len(st["instruction"]), 500)
        # invalid state field is rejected without killing the server
        bad = json.loads(client._command(json.dumps({"cmd": "state", "actions": "nope"})))
        self.assertEqual(bad["reply"], "error")
        self.assertEqual(client._command("ping"), "PONG")

        # confirm question/reason truncated at socket edge
        self.assertEqual(
            client.request_confirm("c-trunc", "Q" * 900, "R" * 900, {"type": "click"}, timeout=2.0),
            "approve",
        )
        self.assertEqual(len(self.events["confirm"]["question"]), 500)
        self.assertEqual(len(self.events["confirm"]["reason"]), 500)

        # invalid annotations rejected without crashing handler
        for bad_ann in (
            {"shape": "bogus", "x": 1, "y": 2},
            {"shape": "circle", "x": "nan", "y": 2},
            {"shape": "circle", "x": 1, "y": 2, "r": -5},
            {"shape": "arrow", "x": 1, "y": 2, "to": [3]},
            {"shape": "arrow", "x": 1, "y": 2, "to": ["a", 4]},
            {"shape": "circle", "x": 1, "y": 2, "ttl_ms": 10},
        ):
            rep = json.loads(
                client._command(json.dumps({"cmd": "annotate", "annotation": bad_ann}))
            )
            self.assertEqual(rep["reply"], "error", bad_ann)
        self.assertEqual(client._command("ping"), "PONG")

    def test_annotation_store_caps_items(self):
        store = AnnotationStore(max_items=3)
        for i in range(5):
            store.add({"shape": "circle", "x": i, "y": i, "r": 5, "ttl_ms": 5000})
        active = store.active()
        self.assertEqual(len(active), 3)
        self.assertEqual([a["x"] for a in active], [2.0, 3.0, 4.0])

    def test_client_disconnect_cancels_confirm_modal(self):
        import socket

        started = threading.Event()
        cancelled = threading.Event()
        finished = threading.Event()

        def confirm(cid, q, r, p, t, cancel_event=None):
            started.set()
            if cancel_event is not None:
                cancel_event.wait(2.0)
            if cancel_event is not None and cancel_event.is_set():
                cancelled.set()
            finished.set()
            return "deny"

        self._start_full(confirm)
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(1.0)
        s.connect(str(self.sock))
        payload = {
            "cmd": "confirm",
            "id": "disc",
            "question": "?",
            "reason": "r",
            "proposed": {},
            "timeout_s": 10,
        }
        s.sendall((json.dumps(payload) + "\n").encode())
        self.assertTrue(started.wait(1.0))
        s.close()  # client vanishes while modal is open
        self.assertTrue(finished.wait(1.0))
        self.assertTrue(cancelled.is_set())
        self.assertEqual(OverlayClient(self.sock, timeout=1.0)._command("ping"), "PONG")

    def test_prepare_created_socket_dir_is_0700(self):
        base = Path(self.td.name) / "newdir"
        sock = base / "overlay.sock"
        srv = OverlayCommandServer(sock, on_hide=lambda s: True, on_show=lambda: True)
        srv.prepare()
        try:
            self.assertEqual(base.stat().st_mode & 0o777, 0o700)
            self.assertEqual(sock.stat().st_mode & 0o777, 0o600)
        finally:
            srv.stop()

    def test_apply_input_regions_flags_retry_until_mapped(self):
        class FakeSurface:
            def __init__(self):
                self.regions = []

            def set_input_region(self, region):
                self.regions.append(region)

        class FakeWindow:
            def __init__(self, surface=None):
                self.surface = surface

            def get_surface(self):
                return self.surface

        flags = {"hud_empty": False, "annotations_empty": False, "panel_normal": False}
        hud = FakeWindow(None)
        ann = FakeWindow(None)
        panel = FakeWindow(FakeSurface())
        pending = apply_input_regions(
            [
                (hud, True, "hud_empty", flags),
                (ann, True, "annotations_empty", flags),
                (panel, False, "panel_normal", flags),
            ]
        )
        self.assertEqual(len(pending), 2)
        self.assertFalse(flags["hud_empty"])
        self.assertFalse(flags["annotations_empty"])
        self.assertTrue(flags["panel_normal"])
        self.assertIsNone(panel.surface.regions[-1])
        # surfaces appear later -> retry flips flags to True with empty regions
        hud.surface = FakeSurface()
        ann.surface = FakeSurface()
        pending = apply_input_regions(
            [
                (hud, True, "hud_empty", flags),
                (ann, True, "annotations_empty", flags),
                (panel, False, "panel_normal", flags),
            ]
        )
        self.assertEqual(pending, [])
        self.assertTrue(flags["hud_empty"])
        self.assertTrue(flags["annotations_empty"])
        self.assertTrue(hud.surface.regions[-1].is_empty())
        self.assertTrue(ann.surface.regions[-1].is_empty())


if __name__ == "__main__":
    unittest.main()

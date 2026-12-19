import io
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from qviendo import capture
from qviendo.overlay import OverlayClient, OverlayCommandServer, OverlayHandshakeError


def make_png(w=1600, h=900, color="white"):
    img = Image.new("RGB", (w, h), color)
    from PIL import ImageDraw

    d = ImageDraw.Draw(img)
    d.rectangle([50, 50, 300, 200], fill="blue")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestCapture(unittest.TestCase):
    def test_downscale_and_jpeg_in_memory_no_disk(self):
        png = make_png(1600, 900)
        with tempfile.TemporaryDirectory() as td:
            before = set(os.listdir(td))
            old = os.getcwd()
            os.chdir(td)
            try:
                frame = capture.process_screenshot_bytes(png)
            finally:
                os.chdir(old)
            after = set(os.listdir(td))
        self.assertEqual(before, after)
        self.assertEqual((frame.orig_width, frame.orig_height), (1600, 900))
        self.assertLessEqual(frame.width, 1280)
        self.assertLessEqual(frame.height, 720)
        self.assertEqual(frame.width, 1280)
        self.assertEqual(frame.height, 720)
        self.assertTrue(frame.jpeg.startswith(b"\xff\xd8"))
        self.assertTrue(frame.jpeg.endswith(b"\xff\xd9"))
        self.assertGreater(len(frame.jpeg), 100)
        self.assertEqual(len(frame.signature), frame.tile_cols * frame.tile_rows)
        self.assertEqual(frame.sha256, __import__("hashlib").sha256(frame.jpeg).hexdigest())

    def test_tile_diff(self):
        a = capture.process_screenshot_bytes(make_png(640, 360, "white"))
        b = capture.process_screenshot_bytes(make_png(640, 360, "black"))
        self.assertTrue(capture.tile_diff(a.signature, b.signature)["changed"])
        self.assertFalse(capture.tile_diff(a.signature, a.signature)["changed"])

    def test_handshake_success_hides_then_captures_then_shows(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            events = []
            state = {"hidden": False}

            def hide(seq):
                state["hidden"] = True
                events.append(("hide", seq))
                return True

            def show():
                state["hidden"] = False
                events.append(("show",))
                return True

            srv = OverlayCommandServer(sock, on_hide=hide, on_show=show)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                png = make_png(800, 600)
                with mock.patch.object(capture, "_run_grim", side_effect=lambda output=None: events.append(("grim", state["hidden"])) or png):
                    frame = capture.capture_with_overlay(
                        client, seq=42, require_overlay=True, window_context={}
                    )
                self.assertTrue(frame.jpeg.startswith(b"\xff\xd8"))
                self.assertEqual(events, [("hide", 42), ("grim", True), ("show",)])
            finally:
                srv.stop()

    def test_handshake_no_ack_aborts_capture(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            srv = OverlayCommandServer(sock, on_hide=lambda seq: False, on_show=lambda: True)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                with mock.patch.object(capture, "_run_grim") as grim:
                    with self.assertRaises(OverlayHandshakeError):
                        capture.capture_with_overlay(
                            client, seq=1, require_overlay=True, window_context={}
                        )
                    grim.assert_not_called()
            finally:
                srv.stop()

    def test_handshake_timeout_when_socket_does_not_reply(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(sock))
            listener.listen(1)
            release = threading.Event()

            def accept_and_stall():
                conn, _ = listener.accept()
                release.wait(1.0)
                conn.close()

            t = threading.Thread(target=accept_and_stall, daemon=True)
            t.start()
            try:
                client = OverlayClient(sock, timeout=0.2)
                t0 = time.monotonic()
                with self.assertRaises(OverlayHandshakeError):
                    client.hide(7, timeout=0.2)
                self.assertGreaterEqual(time.monotonic() - t0, 0.15)
            finally:
                release.set()
                t.join(timeout=1)
                listener.close()

    def test_missing_socket_aborts(self):
        with tempfile.TemporaryDirectory() as td:
            client = OverlayClient(Path(td) / "missing.sock", timeout=0.2)
            with mock.patch.object(capture, "_run_grim") as grim:
                with self.assertRaises(OverlayHandshakeError):
                    capture.capture_with_overlay(
                        client, require_overlay=True, window_context={}
                    )
                grim.assert_not_called()

    def test_resolve_capture_target_uses_window_output_and_rect(self):
        ctx = {
            "source": "qwertywmctl get state",
            "monitor": "DP-3",
            "focused_output": "HDMI-A-1",
            "window_output": {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
            "output": {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
            "outputs": [
                {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
            ],
        }
        target = capture.resolve_capture_target(ctx)
        self.assertEqual(target["output"], "DP-3")
        self.assertEqual(
            target["rect"], {"x": 1920.0, "y": 0.0, "width": 1080.0, "height": 1920.0}
        )
        self.assertEqual(capture.resolve_capture_target({})["output"], None)
        bad = dict(ctx, monitor="NO-SUCH", window_output=None, output=None)
        bad.pop("focused_output", None)
        self.assertIsNone(capture.resolve_capture_target(bad)["output"])

    def test_capture_with_overlay_uses_grim_output_not_combined(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            events = []
            state = {"hidden": False}

            def hide(seq):
                state["hidden"] = True
                events.append(("hide", seq))
                return True

            def show():
                state["hidden"] = False
                events.append(("show",))
                return True

            srv = OverlayCommandServer(sock, on_hide=hide, on_show=show)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                png = make_png(1920, 1080)
                calls = []

                def fake_grim(output=None):
                    calls.append(output)
                    events.append(("grim", state["hidden"], output))
                    return png

                ctx = {
                    "source": "qwertywmctl get state",
                    "monitor": "HDMI-A-1",
                    "focused_output": "HDMI-A-1",
                    "output": {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                    "window_output": {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                    "outputs": [
                        {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                        {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
                    ],
                }
                with mock.patch.object(capture, "_run_grim", side_effect=fake_grim):
                    frame = capture.capture_with_overlay(
                        client, seq=7, require_overlay=True, window_context=ctx
                    )
                self.assertEqual(calls, ["HDMI-A-1"])
                self.assertEqual(
                    events,
                    [("hide", 7), ("grim", True, "HDMI-A-1"), ("show",)],
                )
                self.assertEqual((frame.orig_width, frame.orig_height), (1920, 1080))
                self.assertEqual((frame.width, frame.height), (1280, 720))
                self.assertEqual(frame.output, "HDMI-A-1")
                self.assertEqual(
                    frame.output_rect,
                    {"x": 0.0, "y": 0.0, "width": 1920.0, "height": 1080.0},
                )
                meta = frame.metadata()
                self.assertEqual(meta["output"], "HDMI-A-1")
                self.assertEqual(meta["output_rect"]["width"], 1920.0)
            finally:
                srv.stop()

    def test_capture_output_on_secondary_screen_keeps_offset(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            srv = OverlayCommandServer(sock, on_hide=lambda seq: True, on_show=lambda: True)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                png = make_png(1080, 1920)
                ctx = {
                    "monitor": "DP-3",
                    "focused_output": "DP-3",
                    "output": {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
                    "window_output": {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
                    "outputs": [
                        {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                        {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
                    ],
                }
                with mock.patch.object(capture, "_run_grim", return_value=png) as grim:
                    frame = capture.capture_with_overlay(
                        client, seq=8, require_overlay=True, window_context=ctx
                    )
                grim.assert_called_once_with(output="DP-3")
                self.assertEqual((frame.width, frame.height), (405, 720))
                self.assertEqual((frame.orig_width, frame.orig_height), (1080, 1920))
                self.assertEqual(frame.output_rect["x"], 1920.0)
            finally:
                srv.stop()

    def test_capture_falls_back_to_full_desktop_without_output_or_on_grim_error(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            srv = OverlayCommandServer(sock, on_hide=lambda seq: True, on_show=lambda: True)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                combined = make_png(3000, 1920)
                calls = []

                def fake_grim(output=None):
                    calls.append(output)
                    return combined

                with mock.patch.object(capture, "_run_grim", side_effect=fake_grim):
                    frame = capture.capture_with_overlay(
                        client, seq=9, require_overlay=True, window_context={}
                    )
                self.assertEqual(calls, [None])
                self.assertIsNone(frame.output)
                self.assertIsNone(frame.output_rect)
                self.assertEqual((frame.orig_width, frame.orig_height), (3000, 1920))

                ctx = {
                    "monitor": "HDMI-A-1",
                    "focused_output": "HDMI-A-1",
                    "output": {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                    "window_output": {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                    "outputs": [
                        {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080}
                    ],
                }
                calls.clear()

                def flaky_grim(output=None):
                    calls.append(output)
                    if output:
                        raise capture.CaptureError("grim -o failed")
                    return combined

                with mock.patch.object(capture, "_run_grim", side_effect=flaky_grim):
                    frame2 = capture.capture_with_overlay(
                        client, seq=10, require_overlay=True, window_context=ctx
                    )
                self.assertEqual(calls, ["HDMI-A-1", None])
                self.assertIsNone(frame2.output)
                self.assertIsNone(frame2.output_rect)
                self.assertEqual((frame2.orig_width, frame2.orig_height), (3000, 1920))
            finally:
                srv.stop()


if __name__ == "__main__":
    unittest.main()

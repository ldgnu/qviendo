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


    def test_output_name_validation_rejects_unsafe_names(self):
        for bad in ("../evil", "a b", "HDMI;rm", ""):
            ctx = {
                "monitor": bad,
                "output": {"name": bad, "x": 0, "y": 0, "width": 1920, "height": 1080},
                "window_output": {"name": bad, "x": 0, "y": 0, "width": 1920, "height": 1080},
                "outputs": [{"name": bad, "x": 0, "y": 0, "width": 1920, "height": 1080}],
            }
            self.assertIsNone(capture.resolve_capture_target(ctx)["output"], bad)

    def _ctx_window(self):
        return {
            "source": "qwertywmctl get state",
            "monitor": "HDMI-A-1",
            "focused_output": "HDMI-A-1",
            "geometry": {"x": 100, "y": 50, "width": 800, "height": 600},
            "output": {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
            "window_output": {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
            "outputs": [
                {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
            ],
        }

    def test_capture_mode_window_crops_output_in_ram_and_keeps_global_rect(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            srv = OverlayCommandServer(sock, on_hide=lambda seq: True, on_show=lambda: True)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                png = make_png(1920, 1080)
                with mock.patch.object(capture, "_run_grim", return_value=png) as grim:
                    frame = capture.capture_with_overlay(
                        client, seq=11, require_overlay=True,
                        window_context=self._ctx_window(), capture_mode="window",
                    )
                grim.assert_called_once_with(output="HDMI-A-1")
                self.assertEqual(frame.capture_mode, "window")
                self.assertEqual((frame.orig_width, frame.orig_height), (800, 600))
                self.assertEqual(
                    frame.output_rect,
                    {"x": 100.0, "y": 50.0, "width": 800.0, "height": 600.0},
                )
                self.assertEqual(frame.metadata()["capture_mode"], "window")
            finally:
                srv.stop()

    def test_capture_mode_window_secondary_output_uses_global_window_offset(self):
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
                    "geometry": {"x": 2020, "y": 100, "width": 800, "height": 600},
                    "output": {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
                    "window_output": {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
                    "outputs": [
                        {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                        {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920},
                    ],
                }
                with mock.patch.object(capture, "_run_grim", return_value=png):
                    frame = capture.capture_with_overlay(
                        client, seq=12, require_overlay=True,
                        window_context=ctx, capture_mode="window",
                    )
                self.assertEqual(frame.capture_mode, "window")
                self.assertEqual((frame.orig_width, frame.orig_height), (800, 600))
                self.assertEqual(
                    frame.output_rect,
                    {"x": 2020.0, "y": 100.0, "width": 800.0, "height": 600.0},
                )
            finally:
                srv.stop()

    def test_capture_mode_window_invalid_geometry_fails_closed(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            srv = OverlayCommandServer(sock, on_hide=lambda seq: True, on_show=lambda: True)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                ctx = self._ctx_window()
                ctx.pop("geometry")
                with mock.patch.object(capture, "_run_grim") as grim:
                    with self.assertRaises(capture.CaptureError) as cm:
                        capture.capture_with_overlay(
                            client, seq=13, require_overlay=True,
                            window_context=ctx, capture_mode="window",
                        )
                grim.assert_not_called()
                self.assertIn("ventana", str(cm.exception).lower())
                # fallback resolve target still carries window_rect when present
                ctx["geometry"] = {"x": 5, "y": 6, "width": 100, "height": 80}
                t = capture.resolve_capture_target({"geometry": ctx["geometry"], "outputs": []})
                self.assertIsNone(t["output"])
                self.assertEqual(t["window_rect"]["x"], 5.0)
                self.assertEqual(t["window_rect"]["width"], 100.0)
            finally:
                srv.stop()

    def test_x11_capture_negative_coordinates_signed_format(self):
        png = make_png(10, 10)
        proc = mock.Mock(returncode=0, stdout=png, stderr=b"")
        with mock.patch.object(capture.shutil, "which", side_effect=lambda b: "/bin/maim" if b == "maim" else None):
            with mock.patch.object(capture.subprocess, "run", return_value=proc) as run:
                capture._run_x11_capture({"x": -1920, "y": 0, "width": 800, "height": 600})
                self.assertEqual(run.call_args[0][0], ["/bin/maim", "-g", "800x600-1920+0", "-"])
                capture._run_x11_capture({"x": -1920, "y": -1080, "width": 800, "height": 600})
                self.assertEqual(run.call_args[0][0], ["/bin/maim", "-g", "800x600-1920-1080", "-"])
        with mock.patch.object(capture.shutil, "which", side_effect=lambda b: "/bin/ffmpeg" if b == "ffmpeg" else None):
            with mock.patch.dict(os.environ, {"DISPLAY": ":0.0"}):
                with mock.patch.object(capture.subprocess, "run", return_value=proc) as run:
                    capture._run_x11_capture({"x": -1920, "y": 0, "width": 800, "height": 600})
                    cmd = run.call_args[0][0]
                    self.assertEqual(cmd[cmd.index("-i") + 1], ":0.0+-1920,0")

    def test_capture_x11_window_no_geometry_fails_closed_and_root_crop_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            srv = OverlayCommandServer(sock, on_hide=lambda seq: True, on_show=lambda: True)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                ctx = {
                    "compositor": "i3", "outputs": [], "geometry": None,
                }
                with mock.patch.object(capture, "_run_x11_capture") as cap:
                    with self.assertRaises(capture.CaptureError):
                        capture.capture_with_overlay(
                            client, seq=30, require_overlay=True,
                            window_context=ctx, capture_mode="window",
                        )
                cap.assert_not_called()
                # geometry present but no output rect: X11 captures window region directly
                ctx2 = {
                    "compositor": "i3", "outputs": [],
                    "geometry": {"x": 2020, "y": 100, "width": 800, "height": 600},
                }
                win_png = make_png(800, 600)
                with mock.patch.object(capture, "_run_x11_capture", return_value=win_png) as cap2:
                    frame = capture.capture_with_overlay(
                        client, seq=31, require_overlay=True,
                        window_context=ctx2, capture_mode="window",
                    )
                cap2.assert_called_once_with(
                    {"x": 2020.0, "y": 100.0, "width": 800.0, "height": 600.0}
                )
                self.assertEqual(frame.capture_mode, "window")
                self.assertEqual(frame.output_rect["x"], 2020.0)
                # if region capture fails, root capture + RAM crop to global window rect
                root_png = make_png(3000, 1920)
                calls = []

                def flaky(rect, **kwargs):
                    calls.append(rect)
                    if rect is not None:
                        raise capture.CaptureError("region failed")
                    return root_png

                with mock.patch.object(capture, "_run_x11_capture", side_effect=flaky):
                    frame2 = capture.capture_with_overlay(
                        client, seq=32, require_overlay=True,
                        window_context=ctx2, capture_mode="window",
                    )
                self.assertEqual(calls, [{"x": 2020.0, "y": 100.0, "width": 800.0, "height": 600.0}, None])
                self.assertEqual(frame2.capture_mode, "window")
                self.assertEqual((frame2.orig_width, frame2.orig_height), (800, 600))
                self.assertEqual(frame2.output_rect["x"], 2020.0)
            finally:
                srv.stop()

    def test_detect_capture_backend_wayland_vs_x11(self):
        with mock.patch.dict(os.environ, {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0", "XDG_SESSION_TYPE": "wayland"}, clear=True):
            self.assertEqual(capture.detect_capture_backend({}), "wayland")
        with mock.patch.dict(os.environ, {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}, clear=True):
            self.assertEqual(capture.detect_capture_backend({}), "x11")
        self.assertEqual(capture.detect_capture_backend({"compositor": "i3"}), "x11")
        self.assertEqual(capture.detect_capture_backend({"compositor": "sway"}), "wayland")
        self.assertEqual(capture.detect_capture_backend({"compositor": "qwertywm"}), "wayland")

    def test_x11_capture_maim_argv_region_and_root(self):
        png = make_png(320, 200)
        proc = mock.Mock(returncode=0, stdout=png, stderr=b"")
        with mock.patch.object(capture.shutil, "which", side_effect=lambda b: "/bin/maim" if b == "maim" else None):
            with mock.patch.object(capture.subprocess, "run", return_value=proc) as run:
                out = capture._run_x11_capture({"x": 10, "y": 20, "width": 300, "height": 200})
                self.assertEqual(out, png)
                args, kwargs = run.call_args
                self.assertEqual(args[0], ["/bin/maim", "-g", "300x200+10+20", "-"])
                self.assertFalse(kwargs.get("shell", False))
                capture._run_x11_capture(None)
                self.assertEqual(run.call_args[0][0], ["/bin/maim", "-"])

    def test_x11_capture_ffmpeg_x11grab_argv_region_root_and_display_validation(self):
        png = make_png(320, 200)
        proc = mock.Mock(returncode=0, stdout=png, stderr=b"")
        with mock.patch.object(capture.shutil, "which", side_effect=lambda b: "/bin/ffmpeg" if b == "ffmpeg" else None):
            with mock.patch.dict(os.environ, {"DISPLAY": ":0.0"}):
                with mock.patch.object(capture.subprocess, "run", return_value=proc) as run:
                    capture._run_x11_capture({"x": 10, "y": 20, "width": 300, "height": 200})
                    cmd = run.call_args[0][0]
                    self.assertEqual(cmd[0], "/bin/ffmpeg")
                    self.assertIn("-f", cmd)
                    self.assertIn("x11grab", cmd)
                    idx = cmd.index("-video_size")
                    self.assertEqual(cmd[idx + 1], "300x200")
                    self.assertEqual(cmd[cmd.index("-i") + 1], ":0.0+10,20")
                    self.assertIn("image2pipe", cmd)
                    self.assertEqual(cmd[-1], "pipe:1")
                    self.assertFalse(run.call_args[1].get("shell", False))
                    capture._run_x11_capture(None)
                    cmd2 = run.call_args[0][0]
                    self.assertNotIn("-video_size", cmd2)
                    self.assertEqual(cmd2[cmd2.index("-i") + 1], ":0.0")
            with mock.patch.dict(os.environ, {"DISPLAY": ":0;bad"}, clear=False):
                with self.assertRaises(capture.CaptureError) as cm:
                    capture._run_x11_capture({"x": 0, "y": 0, "width": 10, "height": 10})
                self.assertIn("DISPLAY", str(cm.exception))
            with mock.patch.dict(os.environ, {"DISPLAY": ""}, clear=False):
                with self.assertRaises(capture.CaptureError) as cm2:
                    capture._run_x11_capture({"x": 0, "y": 0, "width": 10, "height": 10})
                self.assertIn("DISPLAY", str(cm2.exception))

    def test_x11_capture_no_tools_clear_error(self):
        with mock.patch.object(capture.shutil, "which", return_value=None):
            with self.assertRaises(capture.CaptureError) as cm:
                capture._run_x11_capture(None)
        self.assertIn("ffmpeg", str(cm.exception).lower())
        self.assertIn("maim", str(cm.exception).lower())

    def test_capture_with_overlay_x11_output_and_window_crop(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            srv = OverlayCommandServer(sock, on_hide=lambda seq: True, on_show=lambda: True)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                png = make_png(1920, 1080)
                ctx = {
                    "compositor": "i3",
                    "source": "i3-msg -t get_tree",
                    "monitor": "HDMI-1",
                    "focused_output": "HDMI-1",
                    "geometry": {"x": 100, "y": 50, "width": 800, "height": 600},
                    "output": {"name": "HDMI-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                    "window_output": {"name": "HDMI-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                    "outputs": [{"name": "HDMI-1", "x": 0, "y": 0, "width": 1920, "height": 1080}],
                }
                with mock.patch.object(capture, "_run_x11_capture", return_value=png) as cap:
                    frame = capture.capture_with_overlay(
                        client, seq=20, require_overlay=True, window_context=ctx, capture_mode="output"
                    )
                cap.assert_called_once_with({"x": 0.0, "y": 0.0, "width": 1920.0, "height": 1080.0})
                self.assertEqual((frame.orig_width, frame.orig_height), (1920, 1080))
                self.assertEqual(frame.output, "HDMI-1")
                self.assertEqual(frame.capture_mode, "output")

                win_png = make_png(800, 600)
                with mock.patch.object(capture, "_run_x11_capture", return_value=win_png) as cap2:
                    frame2 = capture.capture_with_overlay(
                        client, seq=21, require_overlay=True, window_context=ctx, capture_mode="window"
                    )
                cap2.assert_called_once_with({"x": 100.0, "y": 50.0, "width": 800.0, "height": 600.0})
                self.assertEqual(frame2.capture_mode, "window")
                self.assertEqual((frame2.orig_width, frame2.orig_height), (800, 600))
                self.assertEqual(frame2.output_rect, {"x": 100.0, "y": 50.0, "width": 800.0, "height": 600.0})
            finally:
                srv.stop()

    def test_capture_with_overlay_x11_root_fallback_when_no_output(self):
        with tempfile.TemporaryDirectory() as td:
            sock = Path(td) / "overlay.sock"
            srv = OverlayCommandServer(sock, on_hide=lambda seq: True, on_show=lambda: True)
            srv.prepare()
            srv.start()
            try:
                client = OverlayClient(sock, timeout=0.5)
                png = make_png(3000, 1920)
                ctx = {"compositor": "i3", "outputs": [], "geometry": None}
                with mock.patch.object(capture, "_run_x11_capture", return_value=png) as cap:
                    frame = capture.capture_with_overlay(
                        client, seq=22, require_overlay=True, window_context=ctx, capture_mode="output"
                    )
                cap.assert_called_once_with(None)
                self.assertEqual((frame.orig_width, frame.orig_height), (3000, 1920))
                self.assertIsNone(frame.output)
                self.assertEqual(frame.capture_mode, "output")
            finally:
                srv.stop()

if __name__ == "__main__":
    unittest.main()

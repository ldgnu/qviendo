import json
import os
import unittest
from unittest import mock

import qviendo.doctor as doctor


class TestDoctor(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(
            doctor,
            "_compositor_check",
            return_value=self._ready_check("compositor"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _ready_check(self, name, *a, **k):
        return {"status": "ready", "required": True, "detail": {}, "instruction": None}

    def test_no_secret_values_and_presence_only(self):
        with mock.patch.dict(os.environ, {"FREELLMAPI_API_KEY": "SECRET_VALUE_XYZ"}, clear=False):
            with mock.patch.object(doctor, "_binary_check", return_value=self._ready_check("x")):
                with mock.patch.object(doctor, "_uinput_check", return_value=self._ready_check("uinput")):
                    with mock.patch.object(doctor, "_evdev_check", return_value=self._ready_check("evdev")):
                        with mock.patch.object(doctor, "_gtk_layer_shell_check", return_value=self._ready_check("gtk")):
                            with mock.patch.object(doctor, "_cul_check", return_value=self._ready_check("cul")):
                                with mock.patch.object(doctor, "_opencode_checks", return_value={
                                    "opencode_api": self._ready_check("api"),
                                    "opencode_model_primary": self._ready_check("primary"),
                                    "opencode_fallbacks": self._ready_check("fb"),
                                }):
                                    with mock.patch.object(doctor, "_opencode_loopback_check", return_value=self._ready_check("lb")):
                                        with mock.patch.object(doctor, "_gpu_check", return_value=self._ready_check("gpu")):
                                            report = doctor.run_doctor()
        text = json.dumps(report)
        self.assertNotIn("SECRET_VALUE_XYZ", text)
        self.assertTrue(report["checks"]["freellmapi_api_key"]["detail"]["present"])
        self.assertFalse(report["checks"]["freellmapi_api_key"]["detail"]["value_read_or_printed"])
        self.assertEqual(report["overall"]["status"], "ready")
        self.assertEqual(report["overall"]["exit_code"], 0)

    def test_exit_code_with_explicit_blocker_is_zero(self):
        def blocked(name, *a, **k):
            return {"status": "blocked", "required": True, "detail": {}, "instruction": "hacer algo"}

        with mock.patch.object(doctor, "_binary_check", side_effect=blocked):
            with mock.patch.object(doctor, "_uinput_check", return_value=self._ready_check("uinput")):
                with mock.patch.object(doctor, "_evdev_check", return_value=self._ready_check("evdev")):
                    with mock.patch.object(doctor, "_gtk_layer_shell_check", return_value=self._ready_check("gtk")):
                        with mock.patch.object(doctor, "_cul_check", return_value=self._ready_check("cul")):
                            with mock.patch.object(doctor, "_opencode_checks", return_value={}):
                                with mock.patch.object(doctor, "_opencode_loopback_check", return_value=self._ready_check("lb")):
                                    with mock.patch.object(doctor, "_gpu_check", return_value=self._ready_check("gpu")):
                                        report = doctor.run_doctor()
        self.assertEqual(report["overall"]["status"], "blocked")
        self.assertTrue(report["overall"]["all_blockers_have_instructions"])
        self.assertEqual(report["overall"]["exit_code"], 0)

    def test_exit_code_one_if_blocker_without_instruction(self):
        def bad(*a, **k):
            return {"status": "blocked", "required": True, "detail": {}, "instruction": None}

        with mock.patch.object(doctor, "_binary_check", return_value=self._ready_check("x")):
            with mock.patch.object(doctor, "_uinput_check", return_value=self._ready_check("uinput")):
                with mock.patch.object(doctor, "_evdev_check", side_effect=bad):
                    with mock.patch.object(doctor, "_gtk_layer_shell_check", return_value=self._ready_check("gtk")):
                        with mock.patch.object(doctor, "_cul_check", return_value=self._ready_check("cul")):
                            with mock.patch.object(doctor, "_opencode_checks", return_value={}):
                                with mock.patch.object(doctor, "_opencode_loopback_check", return_value=self._ready_check("lb")):
                                    with mock.patch.object(doctor, "_gpu_check", return_value=self._ready_check("gpu")):
                                        report = doctor.run_doctor()
        self.assertEqual(report["overall"]["status"], "blocked")
        self.assertFalse(report["overall"]["all_blockers_have_instructions"])
        self.assertEqual(report["overall"]["exit_code"], 1)

    def test_cul_atspi_only_warning_ready(self):
        out = json.dumps({
            "readiness": {
                "can_register_mcp_tools": True,
                "can_build_accessibility_tree": False,
                "can_send_development_input": True,
                "can_query_windows": True,
                "can_capture_screenshots": False,
                "blockers": [],
            }
        })
        proc = mock.Mock(stdout=out.encode(), returncode=0)
        with mock.patch.object(doctor, "find_cul_binary", return_value="/bin/cul"):
            with mock.patch.object(doctor.subprocess, "run", return_value=proc):
                res = doctor._cul_check()
        self.assertEqual(res["status"], "ready")
        self.assertFalse(res["detail"]["atspi_available"])
        self.assertTrue(any("AT-SPI" in w for w in res["detail"]["warnings"]))

    def test_cul_atspi_blocker_only_warning_ready(self):
        out = json.dumps({
            "readiness": {
                "can_register_mcp_tools": True,
                "can_build_accessibility_tree": False,
                "can_send_development_input": True,
                "can_query_windows": True,
                "can_capture_screenshots": False,
                "blockers": [
                    "AT-SPI accessibility is disabled; enable org.a11y.Status IsEnabled "
                    "or org.gnome.desktop.interface toolkit-accessibility for tree extraction."
                ],
            }
        })
        proc = mock.Mock(stdout=out.encode(), returncode=0)
        with mock.patch.object(doctor, "find_cul_binary", return_value="/bin/cul"):
            with mock.patch.object(doctor.subprocess, "run", return_value=proc):
                res = doctor._cul_check()
        self.assertEqual(res["status"], "ready")
        self.assertTrue(res["detail"]["atspi_blockers"])
        self.assertEqual(res["detail"]["other_blockers"], [])
        self.assertTrue(any("AT-SPI" in w for w in res["detail"]["warnings"]))

    def test_cul_river_exact_activation_blocker_is_warning_ready(self):
        out = json.dumps({
            "readiness": {
                "can_register_mcp_tools": True,
                "can_build_accessibility_tree": False,
                "can_send_development_input": True,
                "can_query_windows": True,
                "can_capture_screenshots": False,
                "blockers": [
                    "Exact window activation is unavailable; app-level focus may work, "
                    "but window_id/title/terminal-targeted input cannot be verified."
                ],
            }
        })
        proc = mock.Mock(stdout=out.encode(), returncode=0)
        with mock.patch.object(doctor, "find_cul_binary", return_value="/bin/cul"):
            with mock.patch.object(doctor.subprocess, "run", return_value=proc):
                res = doctor._cul_check()
        self.assertEqual(res["status"], "ready")
        self.assertFalse(res["detail"]["exact_activation"])
        self.assertTrue(res["detail"]["activation_blockers"])
        self.assertEqual(res["detail"]["other_blockers"], [])
        self.assertTrue(any("window_id" in w or "focused_window" in w for w in res["detail"]["warnings"]))

    def test_cul_activation_blocker_with_missing_capability_stays_blocked(self):
        out = json.dumps({
            "readiness": {
                "can_register_mcp_tools": True,
                "can_build_accessibility_tree": False,
                "can_send_development_input": True,
                "can_query_windows": False,
                "can_capture_screenshots": False,
                "blockers": [
                    "Exact window activation is unavailable; app-level focus may work."
                ],
            }
        })
        proc = mock.Mock(stdout=out.encode(), returncode=0)
        with mock.patch.object(doctor, "find_cul_binary", return_value="/bin/cul"):
            with mock.patch.object(doctor.subprocess, "run", return_value=proc):
                res = doctor._cul_check()
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["detail"]["missing_capabilities"], ["can_query_windows"])
        self.assertEqual(res["detail"]["other_blockers"], [
            "Exact window activation is unavailable; app-level focus may work."
        ])

    def test_cul_non_atspi_blocker_blocked(self):
        out = json.dumps({
            "readiness": {
                "can_register_mcp_tools": True,
                "can_build_accessibility_tree": False,
                "can_send_development_input": True,
                "can_query_windows": True,
                "can_capture_screenshots": False,
                "blockers": [
                    "uinput device /dev/uinput is not writable; grant access to send input."
                ],
                "recommended_next_step": "Grant write access to /dev/uinput and retry.",
            }
        })
        proc = mock.Mock(stdout=out.encode(), returncode=0)
        with mock.patch.object(doctor, "find_cul_binary", return_value="/bin/cul"):
            with mock.patch.object(doctor.subprocess, "run", return_value=proc):
                res = doctor._cul_check()
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["detail"]["other_blockers"], [
            "uinput device /dev/uinput is not writable; grant access to send input."
        ])
        self.assertTrue(res["instruction"])
        self.assertTrue(res["required"])

    def test_opencode_loopback_required_and_ready(self):
        proc = mock.Mock(stdout=b"http://127.0.0.1:49374\n", returncode=0)
        with mock.patch.object(doctor.shutil, "which", return_value="/bin/opencode"):
            with mock.patch.object(doctor.subprocess, "run", return_value=proc):
                res = doctor._opencode_loopback_check()
        self.assertTrue(res["required"])
        self.assertEqual(res["status"], "ready")
        self.assertTrue(res["detail"]["loopback"])
        self.assertEqual(res["detail"]["port"], 49374)

    def test_opencode_loopback_non_loopback_is_required_blocker(self):
        proc = mock.Mock(stdout=b"http://0.0.0.0:49374\n", returncode=0)
        with mock.patch.object(doctor.shutil, "which", return_value="/bin/opencode"):
            with mock.patch.object(doctor.subprocess, "run", return_value=proc):
                res = doctor._opencode_loopback_check()
        self.assertTrue(res["required"])
        self.assertEqual(res["status"], "blocked")
        self.assertFalse(res["detail"]["loopback"])
        self.assertTrue(res["instruction"])

    def test_cul_missing_required_capability_reports_capability_not_atspi(self):
        out = json.dumps({
            "readiness": {
                "can_register_mcp_tools": True,
                "can_build_accessibility_tree": False,
                "can_send_development_input": True,
                "can_query_windows": False,
                "can_capture_screenshots": False,
                "blockers": [],
            }
        })
        proc = mock.Mock(stdout=out.encode(), returncode=0)
        with mock.patch.object(doctor, "find_cul_binary", return_value="/bin/cul"):
            with mock.patch.object(doctor.subprocess, "run", return_value=proc):
                res = doctor._cul_check()
        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["detail"]["missing_capabilities"], ["can_query_windows"])
        self.assertIn("can_query_windows", res["instruction"])
        self.assertNotIn("AT-SPI", res["instruction"])


class TestDoctorSessions(unittest.TestCase):
    def _ready(self, name, *a, **k):
        return {"status": "ready", "required": True, "detail": {}, "instruction": None}

    def test_detect_session_type_envs(self):
        self.assertEqual(doctor.detect_session_type({"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"}), "wayland")
        self.assertEqual(doctor.detect_session_type({"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}), "x11")
        self.assertEqual(doctor.detect_session_type({"DISPLAY": ":0"}), "x11")
        self.assertEqual(doctor.detect_session_type({"I3SOCK": "/tmp/i3"}), "x11")
        self.assertEqual(doctor.detect_session_type({"XDG_SESSION_TYPE": "wayland"}), "wayland")

    def test_run_doctor_i3_ready_without_grim_wtype_layer_shell(self):
        with mock.patch.object(doctor, "detect_session_type", return_value="x11"):
            with mock.patch.object(doctor, "_binary_check", side_effect=self._ready):
                with mock.patch.object(doctor, "_x11_capture_check", return_value=self._ready("capture")):
                    with mock.patch.object(doctor, "_xdotool_check", return_value=self._ready("xdotool")):
                        with mock.patch.object(doctor, "_gtk_x11_overlay_check", return_value=self._ready("gtk-x11")):
                            with mock.patch.object(doctor, "_compositor_check", return_value=self._ready("compositor")) as comp:
                                with mock.patch.object(doctor, "_uinput_check", return_value=self._ready("uinput")):
                                    with mock.patch.object(doctor, "_evdev_check", return_value=self._ready("evdev")):
                                        with mock.patch.object(doctor, "_cul_check", return_value=self._ready("cul")):
                                            with mock.patch.object(doctor, "_opencode_checks", return_value={}):
                                                with mock.patch.object(doctor, "_opencode_loopback_check", return_value=self._ready("loop")):
                                                    with mock.patch.object(doctor, "_opencode_dedicated_check", return_value=self._ready("ded")):
                                                        with mock.patch.object(doctor, "_gpu_check", return_value=self._ready("gpu")):
                                                            report = doctor.run_doctor()
        self.assertEqual(report["overall"]["status"], "ready")
        checks = report["checks"]
        self.assertEqual(checks["session"]["detail"]["type"], "x11")
        self.assertIn("x11_capture", checks)
        self.assertIn("xdotool", checks)
        self.assertIn("gtk_x11_overlay", checks)
        self.assertIn("compositor", checks)
        self.assertNotIn("grim", checks)
        self.assertNotIn("wtype", checks)
        self.assertNotIn("gtk4_layer_shell", checks)
        comp.assert_called_with(session_type="x11")

    def test_i3_missing_x11_capture_blocked_with_instruction(self):
        with mock.patch.object(doctor.shutil, "which", return_value=None):
            res = doctor._x11_capture_check()
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(res["required"])
        self.assertIn("ffmpeg", res["instruction"].lower())
        self.assertIn("maim", res["instruction"].lower())

        def blocked(name, *a, **k):
            return {"status": "blocked", "required": True, "detail": {}, "instruction": "instalar captura X11"}

        with mock.patch.object(doctor, "detect_session_type", return_value="x11"):
            with mock.patch.object(doctor, "_binary_check", side_effect=self._ready):
                with mock.patch.object(doctor, "_x11_capture_check", return_value=blocked("capture")):
                    with mock.patch.object(doctor, "_xdotool_check", return_value=self._ready("xdotool")):
                        with mock.patch.object(doctor, "_gtk_x11_overlay_check", return_value=self._ready("gtk-x11")):
                            with mock.patch.object(doctor, "_compositor_check", return_value=self._ready("compositor")):
                                with mock.patch.object(doctor, "_uinput_check", return_value=self._ready("uinput")):
                                    with mock.patch.object(doctor, "_evdev_check", return_value=self._ready("evdev")):
                                        with mock.patch.object(doctor, "_cul_check", return_value=self._ready("cul")):
                                            with mock.patch.object(doctor, "_opencode_checks", return_value={}):
                                                with mock.patch.object(doctor, "_opencode_loopback_check", return_value=self._ready("loop")):
                                                    with mock.patch.object(doctor, "_opencode_dedicated_check", return_value=self._ready("ded")):
                                                        with mock.patch.object(doctor, "_gpu_check", return_value=self._ready("gpu")):
                                                            report = doctor.run_doctor()
        self.assertEqual(report["overall"]["status"], "blocked")
        self.assertIn("x11_capture", report["overall"]["blockers"])
        self.assertTrue(report["overall"]["all_blockers_have_instructions"])

    def test_compositor_x11_requires_i3_and_wayland_sway_ready(self):
        i3_info = {
            "compositor": "i3", "source": "i3-msg -t get_tree", "available": True,
            "i3msg_present": True, "swaymsg_present": False,
            "errors": [], "context": {
                "app_id": "firefox", "window_title": "mail", "window_id": 555,
                "workspace": "1", "monitor": "HDMI-1",
                "geometry": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                "output": {"name": "HDMI-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                "screen_count": 1, "multiple_screens": False,
            },
        }
        with mock.patch.object(doctor, "probe_compositor", return_value=i3_info):
            res = doctor._compositor_check("x11")
        self.assertEqual(res["status"], "ready")
        self.assertEqual(res["detail"]["compositor"], "i3")
        self.assertTrue(res["detail"]["i3msg_present"])
        qwm_info = dict(i3_info, compositor="qwertywm", source="qwertywmctl get state")
        with mock.patch.object(doctor, "probe_compositor", return_value=qwm_info):
            res2 = doctor._compositor_check("x11")
        self.assertEqual(res2["status"], "blocked")
        self.assertIn("i3", res2["instruction"])
        sway_info = {
            "compositor": "sway", "source": "swaymsg -t get_tree", "available": True,
            "swaymsg_present": True, "errors": [], "context": {
                "app_id": "kitty", "window_title": "term", "monitor": "HDMI-A-1",
                "output": {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080},
                "screen_count": 1, "multiple_screens": False,
            },
        }
        with mock.patch.object(doctor, "probe_compositor", return_value=sway_info):
            res3 = doctor._compositor_check("wayland")
        self.assertEqual(res3["status"], "ready")
        self.assertEqual(res3["detail"]["compositor"], "sway")


class TestDoctorDataDestination(unittest.TestCase):
    def test_data_destination_informative_no_network_no_secrets(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": td}):
                res = doctor._data_destination_check()
        self.assertFalse(res["required"])
        self.assertEqual(res["status"], "optional")
        d = res["detail"]
        self.assertEqual(d["provider"], "opencode-go")
        self.assertEqual(d["model_ref"], "opencode-go/deepseek-v4.1-flash")
        self.assertTrue(d["frames_leave_device"])
        self.assertFalse(d["network_calls"])
        self.assertIn("--private", d["private_capture_option"])
        self.assertFalse(d["consent_recorded"])
        self.assertEqual(d["consent_file"], str(Path(td) / "qviendo" / "consent.json"))
        self.assertIn("opencode-go", res["instruction"])
        self.assertIn("--private", res["instruction"])


class TestDoctorCompositor(unittest.TestCase):
    def test_doctor_compositor_qwertywm_ready_without_swaymsg(self):
        info = {
            "compositor": "qwertywm",
            "source": "qwertywmctl get state",
            "available": True,
            "qwertywmctl_present": True,
            "swaymsg_present": False,
            "errors": [],
            "context": {
                "app_id": "kitty",
                "window_title": "term",
                "workspace": "2",
                "monitor": "HDMI-A-1",
                "geometry": {"x": 0, "y": 24, "width": 1920, "height": 1056},
                "output": {"name": "HDMI-A-1", "width": 1920, "height": 1080, "usable": {"x": 0, "y": 24, "width": 1920, "height": 1056}},
                "screen_count": 1,
                "multiple_screens": False,
            },
        }
        with mock.patch.object(doctor, "probe_compositor", return_value=info):
            res = doctor._compositor_check()
        self.assertTrue(res["required"])
        self.assertEqual(res["status"], "ready")
        self.assertEqual(res["detail"]["compositor"], "qwertywm")
        self.assertEqual(res["detail"]["source"], "qwertywmctl get state")
        self.assertFalse(res["detail"]["swaymsg_required"])
        self.assertFalse(res["detail"]["swaymsg_present"])
        self.assertEqual(res["detail"]["focused_window"]["app_id"], "kitty")
        self.assertEqual(res["detail"]["focused_window"]["title_len"], len("term"))
        self.assertNotIn("window_title", res["detail"]["focused_window"])
        self.assertNotIn("term", json.dumps(res["detail"]))

    def test_doctor_compositor_sway_fallback_ready(self):
        info = {
            "compositor": "sway",
            "source": "swaymsg -t get_tree",
            "available": True,
            "qwertywmctl_present": False,
            "swaymsg_present": True,
            "errors": [],
            "context": {
                "app_id": "firefox",
                "window_title": "web",
                "monitor": "DP-1",
                "output": {"name": "DP-1", "width": 1920, "height": 1080},
                "screen_count": 1,
                "multiple_screens": False,
            },
        }
        with mock.patch.object(doctor, "probe_compositor", return_value=info):
            res = doctor._compositor_check()
        self.assertEqual(res["status"], "ready")
        self.assertEqual(res["detail"]["compositor"], "sway")

    def test_doctor_compositor_absent_blocked_with_instruction(self):
        info = {
            "compositor": "desconocido",
            "source": None,
            "available": False,
            "qwertywmctl_present": False,
            "swaymsg_present": False,
            "errors": ["qwertywmctl no encontrado"],
            "context": {},
        }
        with mock.patch.object(doctor, "probe_compositor", return_value=info):
            res = doctor._compositor_check()
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(res["required"])
        self.assertTrue(res["instruction"])
        self.assertIn("qwertywmctl", res["instruction"])
        self.assertEqual(res["detail"]["compositor"], "desconocido")
        self.assertFalse(res["detail"]["swaymsg_required"])

    def test_doctor_compositor_probe_exception_blocks_without_crash(self):
        with mock.patch.object(doctor, "probe_compositor", side_effect=TypeError("boom")):
            res = doctor._compositor_check()
        self.assertEqual(res["status"], "blocked")
        self.assertTrue(res["required"])
        self.assertTrue(res["instruction"])
        self.assertEqual(res["detail"]["compositor"], "desconocido")
        self.assertTrue(any("TypeError" in e for e in res["detail"]["errors"]))

    def test_doctor_compositor_weird_probe_payload_blocks_without_crash(self):
        for payload in (None, "weird", 123, {"context": "not-a-dict", "available": "yes",
                                             "compositor": 5, "errors": "bad"}):
            with mock.patch.object(doctor, "probe_compositor", return_value=payload):
                res = doctor._compositor_check()
            self.assertEqual(res["status"], "blocked", payload)
            self.assertTrue(res["instruction"])
            self.assertEqual(res["detail"]["focused_window"], None)
            self.assertFalse(res["detail"]["available"])

    def test_doctor_compositor_weird_context_does_not_leak_title(self):
        info = {
            "compositor": "qwertywm",
            "source": "qwertywmctl get state",
            "available": True,
            "context": {
                "app_id": 123,
                "window_title": "SECRET_TITLE_VALUE",
                "workspace": {"bad": 1},
                "monitor": ["bad"],
                "geometry": "bad",
                "output": "weird",
                "screen_count": "many",
                "multiple_screens": "yes",
            },
        }
        with mock.patch.object(doctor, "probe_compositor", return_value=info):
            res = doctor._compositor_check()
        self.assertEqual(res["status"], "ready")
        text = json.dumps(res)
        self.assertNotIn("SECRET_TITLE_VALUE", text)
        self.assertEqual(res["detail"]["focused_window"]["title_len"], len("SECRET_TITLE_VALUE"))
        self.assertIsNone(res["detail"]["focused_window"]["app_id"])
        self.assertIsNone(res["detail"]["output"])
        self.assertIsNone(res["detail"]["screen_count"])
        self.assertIsNone(res["detail"]["multiple_screens"])


if __name__ == "__main__":
    unittest.main()

import json
import unittest
from unittest import mock

import qviendo.compositor as compositor


QWM_STATE = {
    "mode": "independent",
    "focused_output": "HDMI-A-1",
    "focused_window": 9,
    "outputs": [
        {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080,
         "workspace": "2", "focused": True,
         "usable": {"x": 0, "y": 24, "width": 1920, "height": 1056}},
        {"name": "DP-3", "x": 1920, "y": 0, "width": 2560, "height": 1440,
         "workspace": "12", "focused": False,
         "usable": {"x": 1920, "y": 24, "width": 2560, "height": 1416}},
    ],
    "windows": [
        {"id": 8, "app_id": "zen", "title": "other", "workspace": "1",
         "x": 0, "y": 0, "width": 0, "height": 0,
         "actual_width": 1940, "actual_height": 1096, "visible": False, "focused": False},
        {"id": 9, "app_id": "kitty", "title": "term", "workspace": "2",
         "floating": True, "x": 0, "y": 24, "width": 1968, "height": 1058,
         "actual_width": 1968, "actual_height": 1058, "visible": True, "focused": True},
    ],
    "workspaces": [],
}


def proc(stdout_obj):
    data = json.dumps(stdout_obj).encode() if not isinstance(stdout_obj, bytes) else stdout_obj
    return mock.Mock(returncode=0, stdout=data, stderr=b"")


class TestCompositor(unittest.TestCase):
    def test_parse_qwertywm_state_focused_window_output_and_multiscreen(self):
        ctx = compositor.parse_qwertywm_state(QWM_STATE)
        self.assertIsNotNone(ctx)
        self.assertEqual(ctx["compositor"], "qwertywm")
        self.assertEqual(ctx["source"], "qwertywmctl get state")
        self.assertEqual(ctx["app_id"], "kitty")
        self.assertEqual(ctx["window_title"], "term")
        self.assertEqual(ctx["window_id"], 9)
        self.assertEqual(ctx["workspace"], "2")
        self.assertEqual(ctx["monitor"], "HDMI-A-1")
        self.assertEqual(ctx["geometry"]["x"], 0)
        self.assertEqual(ctx["geometry"]["y"], 24)
        self.assertEqual(ctx["geometry"]["width"], 1968)
        self.assertEqual(ctx["geometry"]["height"], 1058)
        self.assertTrue(ctx["floating"])
        self.assertEqual(ctx["focused_output"], "HDMI-A-1")
        self.assertEqual(ctx["output"]["usable"]["y"], 24)
        self.assertEqual(ctx["screen_count"], 2)
        self.assertTrue(ctx["multiple_screens"])

    def test_parse_qwertywm_state_maps_focused_window_workspace_to_output(self):
        state = {
            "focused_output": "HDMI-A-1",
            "focused_window": 9,
            "outputs": [
                {"name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080,
                 "workspace": "3", "focused": True,
                 "usable": {"x": 0, "y": 24, "width": 1920, "height": 1056}},
                {"name": "DP-3", "x": 1920, "y": 0, "width": 1080, "height": 1920,
                 "workspace": "11", "focused": False,
                 "usable": {"x": 1920, "y": 24, "width": 1080, "height": 1896}},
            ],
            "workspaces": [
                {"name": "3", "output": "HDMI-A-1", "visible": True},
                {"name": "11", "output": "DP-3", "visible": True},
            ],
            "windows": [
                {"id": 9, "app_id": "qviendo-sandbox", "title": "sandbox", "workspace": "11",
                 "x": 1920, "y": 0, "width": 1080, "height": 1920,
                 "actual_width": 1080, "actual_height": 1920, "visible": True, "focused": True},
            ],
        }
        ctx = compositor.parse_qwertywm_state(state)
        self.assertEqual(ctx["focused_output"], "HDMI-A-1")
        self.assertEqual(ctx["workspace"], "11")
        self.assertEqual(ctx["monitor"], "DP-3")
        self.assertEqual(ctx["output"]["name"], "DP-3")
        self.assertEqual(ctx["window_output"]["x"], 1920)
        self.assertEqual(ctx["output"]["width"], 1080)

    def test_parse_qwertywm_state_rejects_invalid(self):
        self.assertIsNone(compositor.parse_qwertywm_state({"foo": "bar"}))
        self.assertIsNone(compositor.parse_qwertywm_state([]))
        self.assertIsNone(compositor.parse_qwertywm_state({"windows": "nope"}))

    def test_probe_uses_qwertywmctl_state_and_not_swaymsg(self):
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return proc(QWM_STATE)

        with mock.patch.object(compositor.shutil, "which", side_effect=lambda b: "/bin/" + b if b == "qwertywmctl" else None):
            with mock.patch.object(compositor.subprocess, "run", side_effect=fake_run):
                info = compositor.probe(timeout=1.0, use_cul=False)
        self.assertTrue(info["available"])
        self.assertEqual(info["compositor"], "qwertywm")
        self.assertEqual(info["source"], "qwertywmctl get state")
        self.assertEqual(info["context"]["app_id"], "kitty")
        self.assertEqual(calls[0], ["qwertywmctl", "get", "state"])
        self.assertEqual(len(calls), 1)

    def test_probe_qwertywm_invalid_json_falls_back_to_sway(self):
        tree = {
            "type": "root",
            "nodes": [{
                "type": "output", "name": "DP-1", "focused": True,
                "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                "nodes": [{
                    "type": "workspace", "name": "1", "focused": True,
                    "nodes": [{
                        "type": "con", "focused": True, "app_id": "firefox",
                        "name": "web", "id": 77,
                        "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                    }],
                }],
            }],
        }
        results = [proc(b"not json"), proc(tree)]

        with mock.patch.object(compositor.shutil, "which", side_effect=lambda b: "/bin/" + b if b in ("qwertywmctl", "swaymsg") else None):
            with mock.patch.object(compositor.subprocess, "run", side_effect=results):
                info = compositor.probe(timeout=1.0, use_cul=False)
        self.assertTrue(info["available"])
        self.assertEqual(info["compositor"], "sway")
        self.assertEqual(info["source"], "swaymsg -t get_tree")
        self.assertEqual(info["context"]["app_id"], "firefox")
        self.assertEqual(info["context"]["monitor"], "DP-1")
        self.assertTrue(info["errors"])
        self.assertFalse(info["qwertywmctl_present"] is False and info["swaymsg_present"] is False)

    def test_parse_qwertywm_state_weird_outputs_types_do_not_raise(self):
        for weird in (1, True, "x", {}, [1, True, "x"]):
            state = dict(QWM_STATE)
            state["outputs"] = weird
            ctx = compositor.parse_qwertywm_state(state)
            self.assertIsInstance(ctx, dict, weird)
            self.assertEqual(ctx["screen_count"], 0)
            self.assertEqual(ctx["app_id"], "kitty")

    def test_parse_qwertywm_state_weird_usable_is_ignored(self):
        for usable in ("bad", 123, True, ["x"], {"x": "bad", "y": True, "width": [], "height": None}):
            state = dict(QWM_STATE)
            state["outputs"] = [{
                "name": "HDMI-A-1", "x": 0, "y": 0, "width": 1920, "height": 1080,
                "workspace": "2", "focused": True, "usable": usable,
            }]
            ctx = compositor.parse_qwertywm_state(state)
            self.assertIsInstance(ctx, dict, usable)
            out = ctx["output"]
            self.assertEqual(out["usable"]["x"], 0)
            self.assertEqual(out["usable"]["y"], 0)
            self.assertEqual(out["usable"]["width"], 1920)
            self.assertEqual(out["usable"]["height"], 1080)

    def test_parse_qwertywm_state_weird_windows_entries_and_fields(self):
        state = {
            "focused_window": "not-a-number",
            "focused_output": "HDMI-A-1",
            "outputs": [{"name": "HDMI-A-1", "width": 1920, "height": 1080}],
            "windows": [
                1, True, "x", [],
                {"id": "bad", "focused": "true", "title": 123, "app_id": ["x"],
                 "floating": "true", "fullscreen": "false", "visible": "false"},
                {"id": 5, "focused": True, "app_id": "kitty", "title": "term",
                 "workspace": "2", "floating": "yes", "fullscreen": "false",
                 "visible": "false", "x": True, "y": "bad", "width": float("inf"),
                 "actual_width": "big", "actual_height": False},
            ],
        }
        ctx = compositor.parse_qwertywm_state(state)
        self.assertIsInstance(ctx, dict)
        self.assertEqual(ctx["screen_count"], 1)
        # selected the only window with focused is True (real bool)
        self.assertEqual(ctx["window_id"], 5)
        self.assertEqual(ctx["app_id"], "kitty")
        self.assertEqual(ctx["window_title"], "term")
        self.assertFalse(ctx["floating"])
        self.assertFalse(ctx["fullscreen"])
        self.assertFalse(ctx["visible"])
        self.assertIsNone(ctx["geometry"]["x"])
        self.assertIsNone(ctx["geometry"]["y"])
        self.assertIsNone(ctx["geometry"]["width"])

    def test_parse_qwertywm_state_focused_string_false_not_focused(self):
        state = {
            "focused_window": 999,
            "outputs": [],
            "windows": [{"id": 1, "focused": "false", "app_id": "zen", "title": 99,
                         "floating": "false", "visible": "false"}],
        }
        ctx = compositor.parse_qwertywm_state(state)
        self.assertIsInstance(ctx, dict)
        # string "false" is not a real bool -> no focused window selected
        self.assertNotIn("app_id", ctx)
        self.assertNotIn("window_id", ctx)
        self.assertNotIn("workspace", ctx)

    def test_parse_sway_tree_weird_nodes_and_floating_nodes_do_not_raise(self):
        for nodes, floating in ((1, None), (None, True), ("x", "y"), ({}, []), (True, 1)):
            tree = {"type": "root", "nodes": nodes, "floating_nodes": floating}
            if floating is not None:
                tree["floating_nodes"] = floating
            ctx = compositor.parse_sway_tree(tree)
            self.assertIsInstance(ctx, dict)
            self.assertEqual(ctx["screen_count"], 0)
        nested = {"type": "root", "nodes": [{"type": "output", "name": "DP-1", "nodes": 1,
                                             "floating_nodes": True}], "floating_nodes": False}
        ctx = compositor.parse_sway_tree(nested)
        self.assertIsInstance(ctx, dict)
        self.assertEqual(ctx["focused_output"], "DP-1")

    def test_parse_sway_tree_rejects_non_tree_json(self):
        self.assertIsNone(compositor.parse_sway_tree({"outputs": 123}))
        self.assertIsNone(compositor.parse_sway_tree({"type": 1}))
        self.assertIsNone(compositor.parse_sway_tree([]))

    def test_probe_weird_qwertywm_json_does_not_raise(self):
        weird = {"windows": {"not": "list"}, "focused_window": 1, "outputs": 1}
        with mock.patch.object(compositor.shutil, "which", side_effect=lambda b: "/bin/" + b if b == "qwertywmctl" else None):
            with mock.patch.object(compositor.subprocess, "run", return_value=proc(weird)):
                info = compositor.probe(timeout=1.0, use_cul=False)
        self.assertFalse(info["available"])
        self.assertTrue(info["errors"])

    def test_probe_wraps_parser_exceptions(self):
        with mock.patch.object(compositor.shutil, "which", side_effect=lambda b: "/bin/" + b if b == "qwertywmctl" else None):
            with mock.patch.object(compositor.subprocess, "run", return_value=proc({})):
                with mock.patch.object(compositor, "parse_qwertywm_state", side_effect=TypeError("boom")):
                    info = compositor.probe(timeout=1.0, use_cul=False)
        self.assertFalse(info["available"])
        self.assertTrue(any("TypeError" in e for e in info["errors"]))

    def test_probe_qwertywm_falls_back_to_sway_not_misparsing_same_json(self):
        weird = {"outputs": 1, "windows": "bad", "focused_window": True}
        results = [proc(weird), proc(weird)]
        with mock.patch.object(compositor.shutil, "which", side_effect=lambda b: "/bin/" + b if b in ("qwertywmctl", "swaymsg") else None):
            with mock.patch.object(compositor.subprocess, "run", side_effect=results):
                info = compositor.probe(timeout=1.0, use_cul=False)
        self.assertFalse(info["available"])
        self.assertEqual(info["compositor"], "qwertywm")

    def test_parse_i3_tree_x11_class_multiscreen_and_window_rect_formula(self):
        tree = {
            "id": 1, "type": "root", "name": "root",
            "focus": [10, 9],
            "nodes": [
                {
                    "id": 2, "type": "output", "name": "HDMI-1", "focused": False,
                    "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                    "nodes": [
                        {
                            "id": 3, "type": "workspace", "name": "1", "focused": False,
                            "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                            "nodes": [
                                {"id": 4, "type": "con", "name": "term",
                                 "window": 444, "focused": False,
                                 "window_properties": {"class": "Kitty", "instance": "kitty", "title": "term"},
                                 "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                                 "nodes": [], "floating_nodes": []},
                            ],
                        }
                    ],
                },
                {
                    "id": 5, "type": "output", "name": "DP-3", "focused": False,
                    "rect": {"x": 1920, "y": 0, "width": 1080, "height": 1920},
                    "nodes": [
                        {
                            "id": 6, "type": "workspace", "name": "2", "focused": True,
                            "rect": {"x": 1920, "y": 0, "width": 1080, "height": 1920},
                            "nodes": [
                                {"id": 9, "type": "floating_con", "name": "Firefox — mail",
                                 "window": 555, "focused": True,
                                 "window_properties": {"class": "Firefox", "instance": "Navigator", "title": "Firefox — mail"},
                                 "rect": {"x": 1920, "y": 0, "width": 1080, "height": 1920},
                                 "window_rect": {"x": 2, "y": 24, "width": 1076, "height": 1800},
                                 "nodes": [], "floating_nodes": []},
                            ],
                        }
                    ],
                },
            ],
            "floating_nodes": [],
        }
        outs = [
            {"name": "HDMI-1", "active": False, "primary": True, "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}},
            {"name": "DP-3", "active": True, "primary": False, "rect": {"x": 1920, "y": 0, "width": 1080, "height": 1920}},
        ]
        ctx = compositor.parse_i3_tree(tree, outs)
        self.assertEqual(ctx["compositor"], "i3")
        self.assertEqual(ctx["app_id"], "firefox")
        self.assertEqual(ctx["window_title"], "Firefox — mail")
        self.assertEqual(ctx["window_id"], 555)
        self.assertEqual(ctx["workspace"], "2")
        self.assertEqual(ctx["monitor"], "DP-3")
        self.assertEqual(ctx["focused_output"], "DP-3")
        self.assertEqual(ctx["geometry"]["x"], 1922)  # rect.x + window_rect.x
        self.assertEqual(ctx["geometry"]["y"], 24)    # rect.y + window_rect.y
        self.assertEqual(ctx["geometry"]["width"], 1076)
        self.assertEqual(ctx["geometry"]["height"], 1800)
        self.assertTrue(ctx["floating"])
        self.assertTrue(ctx["multiple_screens"])
        self.assertEqual(ctx["screen_count"], 2)
        self.assertEqual(ctx["output"]["x"], 1920)
        self.assertEqual(ctx["output_rect"]["width"], 1080)
        self.assertEqual(ctx["outputs"][0]["primary"], True)

    def test_parse_i3_tree_focus_list_without_focused_flags(self):
        tree = {
            "type": "root", "focus": [3],
            "nodes": [{
                "type": "output", "name": "HDMI-1",
                "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                "nodes": [{
                    "type": "workspace", "name": "1",
                    "nodes": [
                        {"type": "con", "id": 2, "name": "a", "window": 20,
                         "rect": {"x": 0, "y": 0, "width": 960, "height": 1080}},
                        {"type": "con", "id": 3, "name": "b", "window": 30,
                         "window_properties": {"class": "XTerm"},
                         "rect": {"x": 960, "y": 0, "width": 960, "height": 1080}},
                    ],
                }],
            }],
        }
        ctx = compositor.parse_i3_tree(tree, None)
        self.assertEqual(ctx["app_id"], "xterm")
        self.assertEqual(ctx["window_id"], 30)
        self.assertEqual(ctx["geometry"]["x"], 960)
        self.assertEqual(ctx["focused_output"], "HDMI-1")

    def test_parse_i3_tree_missing_focus_and_weird_json_tolerated(self):
        for weird in (None, [], {}, {"type": 1}):
            self.assertIsNone(compositor.parse_i3_tree(weird))
            self.assertIsNone(compositor.parse_sway_tree(weird))
        weird_root = {"type": "root", "nodes": "bad", "focus": "bad"}
        self.assertIsInstance(compositor.parse_i3_tree(weird_root), dict)
        self.assertIsInstance(compositor.parse_sway_tree(weird_root), dict)
        weird_tree = {
            "type": "root",
            "nodes": [
                1, True, "x",
                {"type": "output", "name": 123, "rect": "bad", "nodes": [{"type": "workspace", "name": {"bad": 1}}]},
                {"type": "con", "focused": "true", "window_properties": "bad", "rect": {"x": "nan", "y": True}},
            ],
        }
        ctx = compositor.parse_i3_tree(weird_tree, [1, "x", {"name": "HDMI-1", "rect": "bad"}])
        self.assertIsInstance(ctx, dict)
        self.assertEqual(ctx["compositor"], "i3")
        self.assertNotIn("app_id", ctx)
        ctx2 = compositor.parse_sway_tree(weird_tree)
        self.assertIsInstance(ctx2, dict)
        self.assertEqual(ctx2["compositor"], "sway")

    def test_probe_uses_i3_msg_before_sway(self):
        tree = {
            "type": "root", "focus": [9],
            "nodes": [{
                "type": "output", "name": "HDMI-1", "focused": True,
                "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                "nodes": [{"type": "workspace", "name": "1", "focused": True, "nodes": [
                    {"type": "con", "id": 9, "name": "term", "window": 99, "focused": True,
                     "window_properties": {"class": "Kitty"},
                     "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}}
                ]}],
            }],
        }
        outs = [{"name": "HDMI-1", "active": True, "primary": True,
                 "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080}}]
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            if cmd[:2] == ["i3-msg", "-t"] or cmd == ["i3-msg", "-t", "get_tree"]:
                return proc(tree)
            if cmd == ["i3-msg", "-t", "get_outputs"]:
                return proc(outs)
            return proc({})

        with mock.patch.object(compositor.shutil, "which", side_effect=lambda b: "/bin/" + b if b in ("i3-msg", "swaymsg") else None):
            with mock.patch.object(compositor.subprocess, "run", side_effect=fake_run):
                info = compositor.probe(timeout=1.0, use_cul=False)
        self.assertTrue(info["available"])
        self.assertEqual(info["compositor"], "i3")
        self.assertEqual(info["source"], "i3-msg -t get_tree")
        self.assertEqual(info["context"]["app_id"], "kitty")
        self.assertEqual(info["context"]["monitor"], "HDMI-1")
        self.assertEqual(info["context"]["geometry"]["width"], 1920)
        self.assertEqual(calls, [
            ["i3-msg", "-t", "get_tree"],
            ["i3-msg", "-t", "get_outputs"],
        ])

    def test_parse_sway_tree_full_shape_x11_class_and_window_id(self):
        tree = {
            "type": "root",
            "nodes": [{
                "type": "output", "name": "HDMI-A-1", "focused": True,
                "rect": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                "nodes": [{
                    "type": "workspace", "name": "1", "focused": True,
                    "nodes": [{
                        "type": "floating_con", "id": 77, "window": 555,
                        "name": "X11 app", "focused": True,
                        "window_properties": {"class": "XTerm", "title": "X11 app"},
                        "rect": {"x": 100, "y": 50, "width": 800, "height": 600},
                        "window_rect": {"x": 2, "y": 24, "width": 796, "height": 576},
                    }],
                }],
            }],
        }
        ctx = compositor.parse_sway_tree(tree)
        self.assertEqual(ctx["compositor"], "sway")
        self.assertEqual(ctx["app_id"], "xterm")
        self.assertEqual(ctx["window_title"], "X11 app")
        self.assertEqual(ctx["window_id"], 555)
        self.assertEqual(ctx["monitor"], "HDMI-A-1")
        self.assertEqual(ctx["focused_output"], "HDMI-A-1")
        self.assertEqual(ctx["geometry"]["x"], 102)
        self.assertEqual(ctx["geometry"]["y"], 74)
        self.assertEqual(ctx["geometry"]["width"], 796)
        self.assertEqual(ctx["geometry"]["height"], 576)
        self.assertTrue(ctx["multiple_screens"] is False)
        self.assertEqual(ctx["outputs"][0]["name"], "HDMI-A-1")

    def test_probe_cul_fallback_reports_river(self):
        payload = {
            "ok": True,
            "result": {
                "focused_window": {
                    "app_id": "kitty", "title": "term", "window_id": 123,
                    "bounds": None, "workspace": None,
                }
            },
        }

        class FakeCul:
            def __init__(self, *a, **k):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def call_tool(self, name, args, timeout=None):
                assert name == "focused_window"
                return payload

        with mock.patch.object(compositor.shutil, "which", return_value=None):
            with mock.patch.object(compositor, "detect_compositor_name", return_value="river"):
                with mock.patch("qviendo.executor.find_cul_binary", return_value="/bin/computer-use-linux"):
                    with mock.patch("qviendo.executor.CulExecutor", FakeCul):
                        info = compositor.probe(timeout=1.0, use_cul=True)
        self.assertTrue(info["available"])
        self.assertEqual(info["compositor"], "river")
        self.assertEqual(info["source"], "computer-use-linux focused_window")
        self.assertEqual(info["context"]["app_id"], "kitty")
        self.assertEqual(info["context"]["window_title"], "term")

    def test_probe_no_sources_available(self):
        with mock.patch.object(compositor.shutil, "which", return_value=None):
            with mock.patch.object(compositor, "detect_compositor_name", return_value="desconocido"):
                info = compositor.probe(timeout=0.5, use_cul=False)
        self.assertFalse(info["available"])
        self.assertEqual(info["compositor"], "desconocido")
        self.assertIsNone(info["source"])
        self.assertEqual(info["context"], {})
        self.assertTrue(info["errors"])

    def test_window_context_returns_empty_on_no_source(self):
        with mock.patch.object(compositor, "probe", return_value={"available": False, "context": {}}):
            self.assertEqual(compositor.window_context(), {})

    def test_session_focused_window_context_delegates_to_compositor(self):
        import qviendo.session as session

        with mock.patch.object(session, "_compositor_window_context", return_value={"app_id": "kitty", "window_title": "t", "workspace": "2"}) as fn:
            got = session.focused_window_context(timeout=0.7)
        self.assertEqual(got["workspace"], "2")
        fn.assert_called_once_with(timeout=0.7)


if __name__ == "__main__":
    unittest.main()

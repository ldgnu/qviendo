import json
import stat
import tempfile
import threading
import unittest
from pathlib import Path

from qviendo.executor import (
    CUL_ENV_ALLOWLIST,
    CulExecutor,
    ExecutorAborted,
    UnsupportedAction,
    build_cul_env,
)

FIXTURE = Path(__file__).parent / "fixtures" / "cul_tools.json"


class TestExecutorMapping(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE.read_text())
        cls.schemas = {n: t["inputSchema"] for n, t in cls.fixture["tools"].items()}

    def assert_conforms(self, tool, args):
        schema = self.schemas[tool]
        props = set(schema.get("properties", {}).keys())
        self.assertTrue(set(args).issubset(props), f"{tool}: extra args {set(args)-props}")
        for req in schema.get("required", []):
            self.assertIn(req, args, f"{tool}: missing required {req}")

    def test_click_variants(self):
        checks = [
            ({"type": "click", "x": 10.4, "y": 20.6}, "click", {"x": 10, "y": 21, "button": "left"}),
            ({"type": "double_click", "x": 5, "y": 6}, "click", {"x": 5, "y": 6, "button": "left", "click_count": 2}),
            ({"type": "right_click", "x": 7, "y": 8}, "click", {"x": 7, "y": 8, "button": "right"}),
        ]
        for action, tool, expected in checks:
            t, args = CulExecutor.translate_action(action)
            self.assertEqual((t, args), (tool, expected))
            self.assert_conforms(tool, args)

    def test_drag_type_press_scroll(self):
        cases = [
            ({"type": "drag", "from": [1, 2], "to": [3, 4]}, "drag", {"start_x": 1, "start_y": 2, "end_x": 3, "end_y": 4}),
            ({"type": "type_text", "text": "hola"}, "type_text", {"text": "hola"}),
            ({"type": "press_key", "keys": "Ctrl+L"}, "press_key", {"key": "Ctrl+L"}),
            ({"type": "press_key", "keys": "Return", "target": "Terminal"}, "press_key", {"key": "Return", "title": "Terminal"}),
            ({"type": "scroll", "x": 10, "y": 20, "direction": "down", "amount": 5}, "scroll", {"x": 10, "y": 20, "direction": "down", "pages": 1.0}),
        ]
        for action, tool, expected in cases:
            t, args = CulExecutor.translate_action(action)
            self.assertEqual(t, tool)
            for k, v in expected.items():
                if isinstance(v, float):
                    self.assertAlmostEqual(args[k], v)
                else:
                    self.assertEqual(args[k], v)
            self.assert_conforms(tool, args)

    def test_unsupported_fields_raise(self):
        with self.assertRaises(UnsupportedAction):
            CulExecutor.translate_action({"type": "click", "x": 1, "y": 1, "modifiers": ["ctrl"]})
        with self.assertRaises(UnsupportedAction):
            CulExecutor.translate_action({"type": "drag", "from": [1, 1], "to": [2, 2], "duration_ms": 200})
        with self.assertRaises(UnsupportedAction):
            CulExecutor.translate_action({"type": "drag", "from": [1, 1], "to": [2, 2], "button": "right"})
        with self.assertRaises(UnsupportedAction):
            CulExecutor.translate_action({"type": "annotate", "shape": "circle", "x": 1, "y": 1})

    def test_wait_is_cancelable_in_small_slices(self):
        sleeps = []
        ev = threading.Event()

        def fake_sleep(s):
            sleeps.append(s)
            if len(sleeps) >= 2:
                ev.set()

        with self.assertRaises(ExecutorAborted):
            CulExecutor.wait_cancelable(5000, abort_event=ev, sleep=fake_sleep)
        self.assertEqual(len(sleeps), 2)
        self.assertTrue(all(s <= 0.05 for s in sleeps))
        sleeps.clear()
        ev2 = threading.Event()
        res = CulExecutor.wait_cancelable(120, abort_event=ev2, sleep=sleeps.append)
        self.assertEqual(res, {"ok": True, "waited_ms": 120})
        self.assertAlmostEqual(sum(sleeps), 0.12, places=3)

    def test_minimal_env_does_not_leak_secrets(self):
        fake = {
            "PATH": "/usr/bin",
            "HOME": "/home/x",
            "XDG_RUNTIME_DIR": "/run/user/1000",
            "WAYLAND_DISPLAY": "wayland-1",
            "SWAYSOCK": "/run/user/1000/sway.sock",
            "FREELLMAPI_API_KEY": "SECRET_SHOULD_NOT_LEAK",
            "GROQ_API_KEY": "SECRET2",
            "OPENCODE_SESSION": "session-token",
        }
        env = build_cul_env(fake)
        self.assertEqual(
            set(env) - {"COMPUTER_USE_LINUX_INDICATOR", "COMPUTER_USE_LINUX_ENABLE_SHELL", "COMPUTER_USE_LINUX_ENABLE_REPL"},
            set(k for k in fake if k in CUL_ENV_ALLOWLIST),
        )
        self.assertNotIn("FREELLMAPI_API_KEY", env)
        self.assertNotIn("GROQ_API_KEY", env)
        self.assertNotIn("OPENCODE_SESSION", env)
        self.assertEqual(env["COMPUTER_USE_LINUX_ENABLE_SHELL"], "0")
        self.assertEqual(env["COMPUTER_USE_LINUX_ENABLE_REPL"], "0")
        self.assertEqual(env["COMPUTER_USE_LINUX_INDICATOR"], "0")

    def test_mock_mcp_stdio_server(self):
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "fake-cul"
            log = Path(td) / "calls.jsonl"
            fake.write_text(
                "#!/usr/bin/env python3\n"
                "import sys,json\n"
                f"log={str(log)!r}\n"
                "for line in sys.stdin:\n"
                "    msg=json.loads(line)\n"
                "    if 'id' not in msg: continue\n"
                "    method=msg.get('method')\n"
                "    if method=='initialize':\n"
                "        res={'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'fake','version':'0'}}\n"
                "    elif method=='tools/list':\n"
                "        res={'tools':[{'name':'click','inputSchema':{'type':'object','properties':{'x':{'type':'integer'}},'required':['x']}}]}\n"
                "    elif method=='tools/call':\n"
                "        open(log,'a').write(json.dumps(msg['params'])+'\\n')\n"
                "        res={'content':[{'type':'text','text':json.dumps({'ok':True,'echo':msg['params']})}],'isError':False}\n"
                "    else: res={}\n"
                "    print(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':res}), flush=True)\n"
            )
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            ex = CulExecutor(binary=str(fake), timeout=3)
            try:
                ex.start()
                tools = ex.list_tools()
                self.assertEqual(tools[0]["name"], "click")
                out = ex.execute_action({"type": "click", "x": 12, "y": 34})
                self.assertTrue(out["ok"])
                self.assertEqual(out["tool"], "click")
                self.assertEqual(out["arguments"]["x"], 12)
                logged = json.loads(log.read_text().strip())
                self.assertEqual(logged["name"], "click")
                self.assertEqual(logged["arguments"]["x"], 12)
                out2 = ex.execute_action({"type": "wait", "ms": 5})
                self.assertEqual(out2, {"ok": True, "waited_ms": 5})
            finally:
                ex.close()


if __name__ == "__main__":
    unittest.main()

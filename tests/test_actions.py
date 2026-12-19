import unittest

from qviendo.actions import ActionValidationError, validate_action, validate_envelope


class TestActions(unittest.TestCase):
    def test_valid_click_envelope(self):
        env = validate_envelope(
            {
                "protocol": 1,
                "say": "Click en Continuar",
                "heard_text": None,
                "actions": [{"type": "click", "x": 300, "y": 250}],
            }
        )
        self.assertEqual(env["actions"][0]["button"], "left")
        self.assertEqual(env["actions"][0]["x"], 300)

    def test_valid_multi_action_and_defaults(self):
        env = validate_envelope(
            {
                "protocol": 1,
                "say": "ok",
                "actions": [
                    {"type": "type_text", "text": "Javier"},
                    {"type": "press_key", "keys": "Ctrl+L"},
                    {"type": "scroll", "x": 10, "y": 20, "direction": "down", "amount": 5},
                ],
            }
        )
        self.assertEqual(len(env["actions"]), 3)

    def test_coordinates_out_of_range(self):
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "click", "x": 2000, "y": 10})
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "click", "x": -1, "y": 10}, frame_width=640, frame_height=360)
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "drag", "from": [1, 1], "to": [9999, 2]})

    def test_unknown_fields_and_types(self):
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "click", "x": 1, "y": 2, "risk": "low"})
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "fly", "x": 1, "y": 2})
        with self.assertRaises(ActionValidationError):
            validate_envelope({"protocol": 1, "say": "x", "actions": [{"type": "wait", "ms": 10}]})
        with self.assertRaises(ActionValidationError):
            validate_envelope({"protocol": 2, "say": "x", "actions": [{"type": "wait", "ms": 100}]})

    def test_unknown_env_field(self):
        with self.assertRaises(ActionValidationError):
            validate_envelope(
                {"protocol": 1, "say": "x", "extra": 1, "actions": [{"type": "wait", "ms": 100}]}
            )

    def test_lengths_and_control_bytes(self):
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "type_text", "text": "a" * 2001})
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "type_text", "text": "hola\x00mundo"})
        ok = validate_action({"type": "type_text", "text": "hola\nmundo"})
        self.assertEqual(ok["text"], "hola\nmundo")
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "wait", "ms": 49})
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "scroll", "x": 1, "y": 1, "direction": "up", "amount": 21})

    def test_press_key_whitelist(self):
        self.assertEqual(validate_action({"type": "press_key", "keys": "Return"})["keys"], "Return")
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "press_key", "keys": "Ctrl+EvilKey"})

    def test_ask_confirm_must_be_only_action(self):
        env = validate_envelope(
            {
                "protocol": 1,
                "say": "confirmar",
                "actions": [
                    {
                        "type": "ask_confirm",
                        "question": "¿Enviar?",
                        "reason": "acción sensible",
                        "proposed": {"type": "click", "x": 10, "y": 10},
                    }
                ],
            }
        )
        self.assertEqual(env["actions"][0]["type"], "ask_confirm")
        with self.assertRaises(ActionValidationError):
            validate_envelope(
                {
                    "protocol": 1,
                    "say": "x",
                    "actions": [
                        {"type": "ask_confirm", "question": "q", "reason": "r", "proposed": {"type": "click", "x": 1, "y": 1}},
                        {"type": "done", "summary": "fin", "ok": True},
                    ],
                }
            )

    def test_done_action(self):
        env = validate_envelope(
            {"protocol": 1, "say": "listo", "actions": [{"type": "done", "summary": "terminado", "ok": True}]}
        )
        self.assertTrue(env["actions"][0]["ok"])
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "done", "summary": "x", "ok": "yes"})

    def test_unsupported_cul_fields_rejected(self):
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "click", "x": 1, "y": 2, "modifiers": ["ctrl"]})
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "drag", "from": [1, 1], "to": [2, 2], "duration_ms": 500})
        with self.assertRaises(ActionValidationError):
            validate_action({"type": "drag", "from": [1, 1], "to": [2, 2], "button": "right"})

    def test_open_app_validation_and_workspace_keys(self):
        env = validate_envelope(
            {
                "protocol": 1,
                "say": "abrir",
                "actions": [{"type": "open_app", "name": "heroic"}],
            }
        )
        self.assertEqual(env["actions"][0], {"type": "open_app", "name": "heroic"})
        self.assertEqual(validate_action({"type": "open_app", "name": "Heroic Games Launcher"})["name"], "Heroic Games Launcher")
        for bad in (
            {"type": "open_app", "name": ""},
            {"type": "open_app", "name": "x" * 101},
            {"type": "open_app", "name": "-flag"},
            {"type": "open_app", "name": "/usr/bin/heroic"},
            {"type": "open_app", "name": "../heroic"},
            {"type": "open_app", "name": "heroic; rm -rf /"},
            {"type": "open_app", "name": "heroic\n"},
            {"type": "open_app", "name": 123},
            {"type": "open_app", "name": "heroic", "args": ["x"]},
        ):
            with self.assertRaises(ActionValidationError, msg=bad):
                validate_action(bad)
        for chord in ("Super+1", "Super+0", "Alt+1", "Super+Shift+Return"):
            self.assertEqual(validate_action({"type": "press_key", "keys": chord})["keys"], chord)

    def test_key_alias_validation_accepts_kp_enter(self):
        self.assertEqual(validate_action({"type": "press_key", "keys": "KP_Enter"})["keys"], "KP_Enter")
        self.assertEqual(validate_action({"type": "press_key", "keys": "Control+W"})["keys"], "Control+W")


if __name__ == "__main__":
    unittest.main()

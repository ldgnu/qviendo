import unittest

from qviendo.policy import Decision, decide, decide_envelope


class TestPolicy(unittest.TestCase):
    def test_password_field_denies_type_text(self):
        d = decide({"type": "type_text", "text": "secreto"}, {"field_role": "password"})
        self.assertEqual(d.level, "deny")
        d2 = decide({"type": "type_text", "text": "secreto"}, {"is_password": True})
        self.assertEqual(d2.level, "deny")

    def test_sensitive_keywords_confirm_click(self):
        for label in ("Enviar mensaje", "Borrar archivo", "Pagar ahora", "Delete"):
            d = decide({"type": "click", "x": 10, "y": 10}, {"target_name": label})
            self.assertEqual(d.level, "confirm", label)

    def test_safe_click_allowed(self):
        d = decide({"type": "click", "x": 10, "y": 10}, {"target_name": "Continuar"})
        self.assertEqual(d.level, "allow")
        self.assertEqual(decide({"type": "annotate", "shape": "circle", "x": 1, "y": 1}).level, "allow")
        self.assertEqual(decide({"type": "wait", "ms": 100}).level, "allow")
        self.assertEqual(decide({"type": "done", "summary": "ok", "ok": True}).level, "allow")

    def test_denylist_app_denies(self):
        d = decide({"type": "click", "x": 10, "y": 10}, {"app_id": "org.keepassxc.KeePassXC"})
        self.assertEqual(d.level, "deny")
        d2 = decide({"type": "type_text", "text": "hola"}, {"app_id": "bitwarden"})
        self.assertEqual(d2.level, "deny")

    def test_type_text_newline_and_long_confirm(self):
        self.assertEqual(decide({"type": "type_text", "text": "linea1\nlinea2"}).level, "confirm")
        self.assertEqual(decide({"type": "type_text", "text": "a" * 501}).level, "confirm")
        self.assertEqual(decide({"type": "type_text", "text": "hola"}).level, "allow")

    def test_return_in_terminal_or_after_typing_confirm(self):
        self.assertEqual(decide({"type": "press_key", "keys": "Return"}, {"in_terminal": True}).level, "confirm")
        self.assertEqual(
            decide(
                {"type": "press_key", "keys": "Return"},
                {"prev_action_type": "type_text", "window_id": "w1", "prev_action_window": "w1"},
            ).level,
            "confirm",
        )
        self.assertEqual(decide({"type": "press_key", "keys": "Ctrl+L"}).level, "allow")

    def test_destructive_keys_and_ask_confirm(self):
        for keys in ("Delete", "Alt+F4", "Ctrl+W", "Ctrl+Q"):
            self.assertEqual(decide({"type": "press_key", "keys": keys}).level, "confirm", keys)
        self.assertEqual(
            decide({"type": "ask_confirm", "question": "?", "reason": "r", "proposed": {"type": "click", "x": 1, "y": 1}}).level,
            "confirm",
        )

    def test_open_app_policy_and_workspace_keys(self):
        self.assertEqual(decide({"type": "open_app", "name": "heroic"}).level, "allow")
        self.assertEqual(decide({"type": "open_app", "name": "firefox-esr"}).level, "allow")
        self.assertEqual(decide({"type": "open_app", "name": "heroic"}, {"window_title": "Enviar"}).level, "allow")
        for bad in ("", "-x", "/bin/sh", "a;b", "x" * 101):
            self.assertEqual(decide({"type": "open_app", "name": bad}).level, "deny", bad)
        for chord in ("Super+1", "Super+0", "Alt+1", "Super+Shift+Return"):
            self.assertEqual(decide({"type": "press_key", "keys": chord}).level, "allow", chord)

    def test_envelope_worst_level(self):
        env = {
            "protocol": 1,
            "say": "x",
            "actions": [
                {"type": "click", "x": 1, "y": 1},
                {"type": "type_text", "text": "secreto"},
            ],
        }
        self.assertEqual(decide_envelope(env, {"field_role": "password"}).level, "deny")
        self.assertEqual(decide_envelope(env, {"target_name": "Enviar"}).level, "confirm")

    def test_kp_enter_alias_confirms_like_enter(self):
        self.assertEqual(decide({"type": "press_key", "keys": "KP_Enter"}, {"in_terminal": True}).level, "confirm")
        self.assertEqual(decide({"type": "press_key", "keys": "Return"}, {"in_terminal": True}).level, "confirm")
        self.assertEqual(decide({"type": "press_key", "keys": "Control+KP_Enter"}, {"in_terminal": True}).level, "confirm")
        self.assertEqual(
            decide({"type": "press_key", "keys": "KP_Enter"}, {"focused_message_field": True}).level,
            "confirm",
        )

    def test_prev_action_in_turn_not_shadowed_by_context(self):
        env = {
            "protocol": 1,
            "say": "x",
            "actions": [
                {"type": "type_text", "text": "hola"},
                {"type": "press_key", "keys": "Return"},
            ],
        }
        self.assertEqual(decide_envelope(env, {"prev_action_type": "click"}).level, "confirm")

    def test_cerrar_sin_guardar_keyword_confirms(self):
        for label in ("Cerrar sin guardar", "Salir sin guardar", "Descartar cambios", "Close without saving"):
            self.assertEqual(
                decide({"type": "click", "x": 10, "y": 10}, {"target_name": label}).level,
                "confirm",
                label,
            )

    def test_denylist_normalized_real_password_manager_ids(self):
        for app_id in ("com.onepassword.onepassword", "com.1password.1password", "me.proton.pass", "org.keepassxc.KeePassXC"):
            self.assertEqual(
                decide({"type": "click", "x": 10, "y": 10}, {"app_id": app_id}).level,
                "deny",
                app_id,
            )


if __name__ == "__main__":
    unittest.main()

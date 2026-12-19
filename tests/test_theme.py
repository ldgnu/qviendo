import unittest
from unittest import mock

from qviendo import overlay as overlay_mod
from qviendo import theme


class FakeCssProvider:
    instances = []

    def __init__(self):
        self.data = b""
        FakeCssProvider.instances.append(self)

    def load_from_data(self, data):
        self.data = data


class FakeDisplay:
    pass


class TestHexTheme(unittest.TestCase):
    def setUp(self):
        theme.reset_theme_cache()
        FakeCssProvider.instances.clear()

    def test_palette_constants_and_css_contain_hex_palette_and_sans(self):
        self.assertEqual(theme.HEX_BG, "#161616")
        self.assertEqual(theme.HEX_DEEP, "#080808")
        self.assertEqual(theme.HEX_HOVER, "#2e2e2e")
        self.assertEqual(theme.HEX_BORDER, "#282828")
        self.assertEqual(theme.HEX_BUTTON, "#242424")
        self.assertEqual(theme.HEX_TEXT, "#fafafa")
        self.assertEqual(theme.HEX_TEXT_SECONDARY, "#b7b7b7")
        self.assertEqual(theme.HEX_MUTED, "#808080")
        self.assertEqual(theme.HEX_ACCENT, "#6bd586")
        self.assertEqual(theme.HEX_ALERT, "#d97772")
        self.assertIn("sans-serif", theme.HEX_FONT)
        self.assertIn("Inter", theme.HEX_FONT)
        self.assertIn("Cantarell", theme.HEX_FONT)
        css = theme.HEX_CSS.lower()
        for color in (
            "#161616", "#080808", "#2e2e2e", "#282828", "#242424",
            "#fafafa", "#b7b7b7", "#808080", "#6bd586", "#d97772",
        ):
            self.assertIn(color, css)
        self.assertIn("sans-serif", css)
        self.assertIn("border-radius: 12px", css)
        self.assertNotIn("#ffffff", css)
        # key component selectors/classes
        for sel in (
            ".hex-card", ".hex-hud", ".hex-panel", ".hex-modal",
            ".hex-title", ".hex-subtitle", ".hex-muted", ".hex-chip",
            ".hex-notice", ".hex-notice-paused", ".hex-dot-active",
            ".hex-dot-idle", "entry.hex-entry", "button.hex-button",
            "button.hex-approve", "button.hex-deny",
            ".qviendo-annotations",
        ):
            self.assertIn(sel, theme.HEX_CSS)
        # overlay re-exports the theme for callers/tests
        self.assertIs(overlay_mod.HEX_CSS, theme.HEX_CSS)
        self.assertEqual(overlay_mod.HEX_PALETTE["accent"], "#6bd586")

    def test_apply_theme_once_per_display_and_dark_preference(self):
        display = FakeDisplay()
        added = []
        settings_calls = []

        class FakeSettings:
            def set_property(self, *a):
                settings_calls.append(a)

        class FakeGtk:
            CssProvider = FakeCssProvider
            STYLE_PROVIDER_PRIORITY_USER = 800

            class StyleContext:
                @staticmethod
                def add_provider_for_display(disp, provider, priority):
                    added.append((disp, provider, priority))

            class Settings:
                @staticmethod
                def get_default():
                    return FakeSettings()

        class FakeGdk:
            class Display:
                @staticmethod
                def get_default():
                    return display

        self.assertTrue(theme.apply_theme(FakeGtk, FakeGdk))
        self.assertFalse(theme.apply_theme(FakeGtk, FakeGdk))
        self.assertEqual(len(added), 1)
        self.assertIs(added[0][0], display)
        self.assertEqual(added[0][2], 800)
        self.assertEqual(len(FakeCssProvider.instances), 1)
        self.assertEqual(FakeCssProvider.instances[0].data.decode("utf-8"), theme.HEX_CSS)
        self.assertIn(("gtk-application-prefer-dark-theme", True), settings_calls)

        class NoDisplayGdk:
            class Display:
                @staticmethod
                def get_default():
                    return None

        self.assertFalse(theme.apply_theme(FakeGtk, NoDisplayGdk))


if __name__ == "__main__":
    unittest.main()

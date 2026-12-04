"""Gemini always uses its dedicated profile rather than copied personal cookies."""
from pathlib import Path
import unittest
from unittest.mock import patch

from src.config import Config, load_config
from src.browser import launch_gemini_context


class FakeChromium:
    def __init__(self):
        self.calls = []
        self.context = object()

    def launch_persistent_context(self, path, **kwargs):
        self.calls.append((path, kwargs))
        return self.context


class FakePlaywright:
    def __init__(self):
        self.chromium = FakeChromium()


class GeminiProfileTests(unittest.TestCase):
    def test_example_defaults_to_existing_chrome_with_persistent_profile(self):
        cfg = load_config(str(Path(__file__).resolve().parent.parent / "config.example.yaml"))
        self.assertEqual(cfg.get("generation.provider"), "gemini")
        self.assertEqual(cfg.get("gemini.browser_mode"), "existing")
        self.assertEqual(cfg.get("gemini.user_data_dir"), ".browser-profile-gemini")
        self.assertIsNone(cfg.get("gemini.use_own_chrome_profile"))
        self.assertIsNone(cfg.get("gemini.recopy_chrome_profile"))
        self.assertEqual(cfg.get("gemini.chrome_channel"), "chrome")

    @patch("src.browser.ensure_dir")
    def test_isolated_mode_uses_dedicated_profile_only(self, mkdir):
        cfg = Config({"browser": {"user_data_dir": ".browser-profile"},
                      "gemini": {"browser_mode": "isolated",
                                 "user_data_dir": ".browser-profile-gemini",
                                 "chrome_channel": "chrome"}})
        pw = FakePlaywright()
        context, browser = launch_gemini_context(pw, cfg, headless=False)
        self.assertIs(context, pw.chromium.context)
        self.assertIsNone(browser)
        path, kwargs = pw.chromium.calls[0]
        from src.gemini_session import dedicated_profile_dir
        self.assertEqual(Path(path), dedicated_profile_dir(cfg))
        mkdir.assert_called_once_with(dedicated_profile_dir(cfg))
        self.assertEqual(kwargs["channel"], "chrome")
        self.assertIn("--profile-directory=Default", kwargs["args"])

    @patch("src.browser.ensure_dir")
    def test_explicit_executable_remains_available(self, mkdir):
        cfg = Config({"gemini": {"browser_mode": "isolated",
                                "user_data_dir": ".browser-profile-gemini",
                                "chrome_executable_path": "C:/Chrome/chrome.exe"}})
        pw = FakePlaywright()
        launch_gemini_context(pw, cfg)
        self.assertEqual(pw.chromium.calls[0][1]["executable_path"], "C:/Chrome/chrome.exe")
        self.assertNotIn("channel", pw.chromium.calls[0][1])


if __name__ == "__main__":
    unittest.main()

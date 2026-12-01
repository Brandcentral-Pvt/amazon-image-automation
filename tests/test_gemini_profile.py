"""Regression tests for Gemini as the default browser automation provider."""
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
    def test_example_defaults_to_gemini_and_named_chrome_profile(self):
        cfg = load_config(str(Path(__file__).resolve().parent.parent / "config.example.yaml"))
        self.assertEqual(cfg.get("generation.provider"), "gemini")
        self.assertEqual(cfg.get("gemini.browser_mode"), "existing")
        self.assertFalse(cfg.get("gemini.use_own_chrome_profile"))
        self.assertEqual(cfg.get("gemini.chrome_profile_name"), "Profile 2")
        self.assertEqual(cfg.get("gemini.chrome_executable_path"), "")
        self.assertEqual(cfg.get("gemini.chrome_user_data_dir"), "")
        self.assertEqual(cfg.get("gemini.chrome_channel"), "chrome")

    @patch("src.browser.ensure_gemini_profile")
    def test_uses_resolved_profile_folder_not_display_name(self, ensure):
        ensure.return_value = (Path("C:/isolated-gemini"), "Profile 2")
        cfg = Config({"browser": {"viewport": {"width": 1440, "height": 900}},
                      "gemini": {"browser_mode": "isolated", "chrome_profile_name": "Profile 2",
                                 "chrome_channel": "chrome"}})
        pw = FakePlaywright()
        context, browser = launch_gemini_context(pw, cfg, headless=False)
        self.assertIs(context, pw.chromium.context)
        self.assertIsNone(browser)
        path, kwargs = pw.chromium.calls[0]
        self.assertEqual(path, str(ensure.return_value[0]))
        self.assertIn("--profile-directory=Profile 2", kwargs["args"])
        self.assertEqual(kwargs["channel"], "chrome")
        self.assertFalse(kwargs["headless"])

    @patch("src.browser.ensure_gemini_profile")
    def test_explicit_executable_is_respected(self, ensure):
        ensure.return_value = (Path("C:/isolated-gemini"), "Profile 4")
        cfg = Config({"gemini": {"browser_mode": "isolated", "chrome_profile_name": "Profile 4",
                                "chrome_executable_path": "C:/Chrome/chrome.exe"}})
        pw = FakePlaywright()
        launch_gemini_context(pw, cfg)
        self.assertEqual(pw.chromium.calls[0][1]["executable_path"], "C:/Chrome/chrome.exe")
        self.assertNotIn("channel", pw.chromium.calls[0][1])

    @patch("src.browser.ensure_dir")
    @patch("src.browser.ensure_gemini_profile")
    def test_isolated_without_copy_uses_only_gemini_profile(self, ensure, mkdir):
        ensure.return_value = None
        cfg = Config({"browser": {"user_data_dir": "/amazon-profile", "cdp_url": "http://127.0.0.1:9222"},
                      "gemini": {"browser_mode": "isolated", "use_own_chrome_profile": False,
                                 "user_data_dir": "/gemini-profile", "chrome_channel": "chrome"}})
        pw = FakePlaywright()
        self.assertEqual(launch_gemini_context(pw, cfg), (pw.chromium.context, None))
        path, kwargs = pw.chromium.calls[0]
        expected = cfg.resolve(cfg.get("gemini.user_data_dir"))
        self.assertEqual(path, str(expected))
        self.assertNotEqual(Path(path), cfg.resolve(cfg.get("browser.user_data_dir")))
        mkdir.assert_called_once_with(expected)
        self.assertEqual(kwargs["channel"], "chrome")
        self.assertIn("--profile-directory=Default", kwargs["args"])


if __name__ == "__main__":
    unittest.main()

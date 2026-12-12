"""Offline checks for manual Google Chrome login and persistent profile reuse."""
from pathlib import Path
from unittest.mock import patch

import pytest

from src.config import Config, ConfigError
from src.gemini_session import (browser_status, dedicated_profile_dir,
                                open_automation_chrome, open_normal_login)


def cfg(tmp_path):
    return Config({
        "browser": {"user_data_dir": str(tmp_path / "scraper")},
        "gemini": {"browser_mode": "existing", "cdp_url": "http://127.0.0.1:9222",
                   "user_data_dir": str(tmp_path / "gemini"),
                   "chrome_executable_path": str(tmp_path / "chrome.exe")},
    })


def test_signin_opens_normal_chrome_without_playwright_or_debugging(tmp_path):
    config = cfg(tmp_path)
    with patch("src.gemini_session.installed_chrome", return_value=Path("/chrome")), \
         patch("src.gemini_session.cdp_reachable", return_value=False), \
         patch("src.gemini_session.subprocess.Popen") as popen:
        path = open_normal_login(config)
    args = popen.call_args.args[0]
    assert args == [str(Path("/chrome")), f"--user-data-dir={path}",
                    "--new-window", "https://gemini.google.com/images"]
    assert not any("debug" in arg or "AutomationControlled" in arg for arg in args)
    assert path == dedicated_profile_dir(config)


def test_same_profile_reused_without_cookie_copy_or_wipe(tmp_path):
    config = cfg(tmp_path)
    profile = dedicated_profile_dir(config)
    marker = profile / "Default" / "Cookies"
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"test-marker-not-a-credential")
    with patch("src.gemini_session.installed_chrome", return_value=Path("/chrome")), \
         patch("src.gemini_session.cdp_reachable", side_effect=[False, True]), \
         patch("src.gemini_session.subprocess.Popen") as popen:
        path, launched = open_automation_chrome(config)
    assert (path, launched) == (profile, True)
    args = popen.call_args.args[0]
    assert f"--user-data-dir={profile}" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert "--remote-debugging-port=9222" in args
    assert marker.read_bytes() == b"test-marker-not-a-credential"
    with patch("src.gemini_session.cdp_reachable", return_value=True), \
         patch("src.gemini_session.subprocess.Popen") as again:
        assert open_automation_chrome(config) == (profile, False)
        again.assert_not_called()


def test_login_refuses_current_automated_browser(tmp_path):
    with patch("src.gemini_session.cdp_reachable", return_value=True), \
         patch("src.gemini_session.subprocess.Popen") as popen:
        with pytest.raises(RuntimeError, match="Close the automation Chrome"):
            open_normal_login(cfg(tmp_path))
        popen.assert_not_called()


def test_profile_is_never_personal_chrome_or_scraper_profile(tmp_path):
    config = cfg(tmp_path)
    with patch("src.gemini_session.chrome_user_data_dir", return_value=tmp_path / "personal"):
        config.data["gemini"]["user_data_dir"] = str(tmp_path / "personal" / "Profile 2")
        with pytest.raises(ValueError, match="dedicated"):
            dedicated_profile_dir(config)
    config.data["gemini"]["user_data_dir"] = str(tmp_path / "scraper")
    with pytest.raises(ValueError, match="dedicated"):
        dedicated_profile_dir(config)


def test_copy_and_refresh_configuration_rejected(tmp_path):
    config = cfg(tmp_path)
    config.data["amazon"] = {"domain": "amazon.in"}
    config.data["output"] = {"root": str(tmp_path / "output")}
    config.data["gemini"]["url"] = "https://gemini.google.com/images"
    config.data["gemini"]["use_own_chrome_profile"] = True
    with pytest.raises(ConfigError, match="Copying"):
        config.validate()


def test_failure_does_not_remove_profile(tmp_path):
    config = cfg(tmp_path)
    profile = dedicated_profile_dir(config)
    marker = profile / "sentinel"
    profile.mkdir(parents=True)
    marker.write_bytes(b"keep")
    with patch("src.gemini_session.installed_chrome", return_value=Path("/chrome")), \
         patch("src.gemini_session.cdp_reachable", return_value=False), \
         patch("src.gemini_session.time.sleep"), \
         patch("src.gemini_session.time.monotonic", side_effect=[0, 9]), \
         patch("src.gemini_session.subprocess.Popen"):
        with pytest.raises(RuntimeError, match="not deleted"):
            open_automation_chrome(config)
    assert marker.read_bytes() == b"keep"


def test_status_never_claims_valid_google_auth(tmp_path):
    config = cfg(tmp_path)
    with patch("src.gemini_session.cdp_reachable", return_value=True):
        info = browser_status(config)
    assert info["cdp_reachable"]
    assert info["google_authentication"] == "unverified"


class FakeGeminiPage:
    def __init__(self, url="https://gemini.google.com/images", body="",
                 prompt=True, sign_in=False):
        self.url = url
        self.body = body
        self.prompt = prompt
        self.sign_in = sign_in

    def locator(self, selector):
        from unittest.mock import Mock
        locator = Mock()
        locator.inner_text.return_value = self.body
        locator.first.is_visible.return_value = (
            self.sign_in if "ServiceLogin" in selector or ":has-text" in selector else self.prompt
        )
        return locator


def test_gemini_ui_classification_never_reads_cookie_values():
    from src.gemini_session import classify_gemini_page

    ready = classify_gemini_page(FakeGeminiPage(), "input")
    assert ready["state"] == "ready"
    signin = classify_gemini_page(FakeGeminiPage(
        url="https://accounts.google.com/signin", prompt=False), "input")
    assert signin["state"] == "needs_login"
    blocked = classify_gemini_page(FakeGeminiPage(
        body="This browser or app may not be secure", prompt=False), "input")
    assert blocked["state"] == "needs_login"
    login_link = classify_gemini_page(FakeGeminiPage(
        prompt=False, sign_in=True), "input")
    assert login_link["state"] == "needs_login"
    missing = classify_gemini_page(FakeGeminiPage(prompt=False), "input")
    assert missing["state"] == "browser_ready"


def test_images_editor_ready_when_only_rich_textarea_is_visible():
    from src.gemini_session import classify_gemini_page
    from unittest.mock import Mock

    class Page:
        url = "https://gemini.google.com/images"

        def locator(self, selector):
            item = Mock()
            item.inner_text.return_value = ""
            item.first.is_visible.return_value = (
                selector == "discovery-images-page rich-textarea"
            )
            return item

    result = classify_gemini_page(Page(), 'div[contenteditable="true"][role="textbox"]')
    assert result["state"] == "ready"


def chatgpt_cfg(tmp_path):
    config = cfg(tmp_path)
    config.data["generation"] = {"provider": "chatgpt"}
    config.data["chatgpt"] = {"url": "https://chatgpt.com/"}
    return config


def test_chatgpt_provider_opens_chatgpt_not_gemini(tmp_path):
    config = chatgpt_cfg(tmp_path)
    with patch("src.gemini_session.installed_chrome", return_value=Path("/chrome")), \
         patch("src.gemini_session.cdp_reachable", return_value=False), \
         patch("src.gemini_session.subprocess.Popen") as popen:
        open_normal_login(config)
    assert popen.call_args.args[0][-1] == "https://chatgpt.com/"
    with patch("src.gemini_session.installed_chrome", return_value=Path("/chrome")), \
         patch("src.gemini_session.cdp_reachable", side_effect=[False, True]), \
         patch("src.gemini_session.subprocess.Popen") as popen:
        open_automation_chrome(config)
    args = popen.call_args.args[0]
    assert args[-1] == "https://chatgpt.com/"
    assert not any("gemini.google.com" in arg for arg in args)


class FakeChatGPTPage:
    def __init__(self, url="https://chatgpt.com/", signed_out=False, editor=True):
        self.url = url
        self._signed_out = signed_out
        self._editor = editor

    def evaluate(self, _script):
        return self._signed_out

    def locator(self, _selector):
        from unittest.mock import Mock
        locator = Mock()
        locator.first.is_visible.return_value = self._editor
        return locator


def test_chatgpt_signed_out_composer_is_not_reported_ready():
    from src.gemini_session import classify_chatgpt_page

    selectors = ("#prompt-textarea",)
    assert classify_chatgpt_page(FakeChatGPTPage(), selectors)["state"] == "ready"
    # chatgpt.com shows a composer to signed-out visitors as well.
    signed_out = classify_chatgpt_page(FakeChatGPTPage(signed_out=True), selectors)
    assert signed_out["state"] == "needs_login"
    auth = classify_chatgpt_page(
        FakeChatGPTPage(url="https://auth.openai.com/log-in", editor=False), selectors)
    assert auth["state"] == "needs_login"
    loading = classify_chatgpt_page(FakeChatGPTPage(editor=False), selectors)
    assert loading["state"] == "browser_ready"


def test_provider_check_uses_the_selected_site(tmp_path):
    from src import gemini_session

    with patch.object(gemini_session, "verify_chatgpt_ui", return_value={"state": "ready"}) as chatgpt, \
         patch.object(gemini_session, "verify_gemini_ui", return_value={"state": "ready"}) as gemini:
        gemini_session.verify_provider_ui(chatgpt_cfg(tmp_path))
        chatgpt.assert_called_once()
        gemini.assert_not_called()
        gemini_session.verify_provider_ui(cfg(tmp_path))
        gemini.assert_called_once()

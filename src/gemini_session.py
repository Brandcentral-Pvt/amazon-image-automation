"""Persistent, operator-owned Google Chrome profile for Gemini.

Google sign-in happens in normal installed Chrome, never in a Playwright
controlled browser. The same dedicated profile is then used for an explicitly
launched loopback-only debugging session.

No Google cookies, tokens, or passwords are read, copied, exported or deleted.
A saved session can still expire or be revoked by Google.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from .backends import backend_url, provider_name
from .browser import _gemini_cdp_endpoint, chrome_user_data_dir
from .config import Config


def dedicated_profile_dir(cfg: Config) -> Path:
    """Return the one persistent Gemini profile without changing its contents."""
    configured = cfg.get("gemini.user_data_dir", ".browser-profile-gemini")
    if not isinstance(configured, str) or not configured.strip():
        raise ValueError("Set gemini.user_data_dir to a stable, dedicated Chrome profile path.")
    raw = cfg.resolve(configured).expanduser()
    if raw.is_symlink():
        raise ValueError("The Gemini profile directory cannot be a symbolic link.")
    profile = raw.resolve()
    personal = chrome_user_data_dir().expanduser().resolve()
    scraper = cfg.resolve(cfg.get("browser.user_data_dir", ".browser-profile")).expanduser().resolve()
    if (profile == personal or profile.is_relative_to(personal)
            or personal.is_relative_to(profile)
            or profile == scraper or profile.is_relative_to(scraper)
            or scraper.is_relative_to(profile)):
        raise ValueError("Gemini needs a dedicated profile, not personal Chrome or scraper data.")
    return profile


def installed_chrome(cfg: Config) -> Path:
    """Find real installed Google Chrome, never Playwright Chromium."""
    configured = str(cfg.get("gemini.chrome_executable_path") or "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return candidate.resolve()
        raise FileNotFoundError(f"Installed Google Chrome not found: {candidate}")
    candidates = []
    if sys.platform == "win32":
        for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            if os.environ.get(env):
                candidates.append(Path(os.environ[env]) / "Google" / "Chrome" / "Application" / "chrome.exe")
        binary = shutil.which("chrome.exe")
    elif sys.platform == "darwin":
        candidates += [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                       Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
        binary = shutil.which("google-chrome")
    else:
        binary = next((path for name in ("google-chrome-stable", "google-chrome")
                       if (path := shutil.which(name))), None)
    if binary:
        candidates.append(Path(binary))
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise FileNotFoundError(
        "Install Google Chrome and set gemini.chrome_executable_path. "
        "Playwright Chromium is not used for Google sign-in."
    )


def cdp_reachable(endpoint: str) -> bool:
    """Query the local Chrome debugging version, never authentication details."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(endpoint.rstrip("/") + "/json/version", timeout=1) as response:
            doc = json.loads(response.read(65537))
            return isinstance(doc, dict) and bool(doc.get("webSocketDebuggerUrl"))
    except (OSError, ValueError):
        return False


def _launch(args: list[str]) -> None:
    try:
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    except OSError as exc:
        raise RuntimeError(f"Unable to start Google Chrome: {exc}") from exc


def _start_url(cfg: Config) -> str:
    """Open the selected provider's site, so ChatGPT runs never start on Gemini."""
    return backend_url(cfg)


def open_normal_login(cfg: Config) -> Path:
    """Open real Chrome for human sign-in with no automation/debugging switches."""
    from .worker_profiles import worker_mode
    if worker_mode(cfg) == "dedicated" and not getattr(cfg, "_worker_bound", False):
        raise ValueError("Open the assigned profile from User management in dedicated mode.")
    if cfg.get("gemini.browser_mode", "existing") != "existing":
        raise ValueError("Set gemini.browser_mode: existing before running login.")
    endpoint = _gemini_cdp_endpoint(cfg)
    if cdp_reachable(endpoint):
        raise RuntimeError("Close the automation Chrome windows before using normal Chrome login.")
    profile = dedicated_profile_dir(cfg)
    executable = installed_chrome(cfg)
    profile.mkdir(parents=True, exist_ok=True)
    _launch([str(executable), f"--user-data-dir={profile}",
             "--new-window", _start_url(cfg)])
    return profile


def open_automation_chrome(cfg: Config) -> tuple[Path, bool]:
    """Explicitly launch an attachable Chrome reusing the normal login profile."""
    from .worker_profiles import worker_mode
    if worker_mode(cfg) == "dedicated" and not getattr(cfg, "_worker_bound", False):
        raise ValueError("Start the assigned profile from User management in dedicated mode.")
    if cfg.get("gemini.browser_mode", "existing") != "existing":
        raise ValueError("Set gemini.browser_mode: existing before browser-start.")
    endpoint = _gemini_cdp_endpoint(cfg)
    parsed = urlsplit(endpoint)
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("The built-in launcher requires an IPv4 loopback debugging address.")
    profile = dedicated_profile_dir(cfg)
    from .worker_profiles import assert_worker_browser
    if cdp_reachable(endpoint):
        assert_worker_browser(cfg)
        return profile, False
    executable = installed_chrome(cfg)
    profile.mkdir(parents=True, exist_ok=True)
    _launch([str(executable), f"--user-data-dir={profile}",
             "--remote-debugging-address=127.0.0.1",
             f"--remote-debugging-port={parsed.port}",
             "--new-window", _start_url(cfg)])
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if cdp_reachable(endpoint):
            assert_worker_browser(cfg)
            return profile, True
        time.sleep(0.25)
    raise RuntimeError(
        "Chrome did not enable local debugging. Close ALL normal Chrome windows "
        "using this dedicated profile, then run browser-start again. "
        "The saved profile and session were not deleted."
    )


def browser_status(cfg: Config) -> dict:
    profile = dedicated_profile_dir(cfg)
    endpoint = _gemini_cdp_endpoint(cfg)
    return {
        "profile": str(profile),
        "profile_exists": profile.is_dir(),
        "cdp_endpoint": endpoint,
        "cdp_reachable": cdp_reachable(endpoint),
        "google_authentication": "unverified",
    }


def classify_gemini_page(page, prompt_selector: str) -> dict[str, str]:
    """Read-only Gemini UI readiness check, without accessing Google cookies."""
    url = str(page.url or "")
    if urlsplit(url).hostname == "accounts.google.com":
        return {"state": "needs_login",
                "detail": "Google requires a sign-in. Use Connect Gemini in normal Chrome."}
    try:
        text = page.locator("body").inner_text(timeout=2000).lower()
    except Exception:
        text = ""
    if ("browser or app may not be secure" in text
            or "couldn't sign you in" in text):
        return {"state": "needs_login",
                "detail": "Google blocked the sign-in screen in this browser. Use normal Chrome to sign in."}
    try:
        sign_in = page.locator(
            'a[href*="ServiceLogin"], button:has-text("Sign in"), a:has-text("Sign in")'
        ).first.is_visible(timeout=500)
    except Exception:
        sign_in = False
    if sign_in:
        return {"state": "needs_login",
                "detail": "Gemini is asking you to sign in. Close the automation Chrome and use Connect Gemini."}
    # The dedicated Images page can wrap the editor inside rich-textarea,
    # rather than the normal chat's role=textbox element.
    prompt_visible = False
    for candidate in (
        'discovery-images-page rich-textarea [contenteditable="true"]',
        'discovery-images-page rich-textarea',
        'div[contenteditable="true"][aria-label="Enter a prompt for Gemini"]',
        prompt_selector,
    ):
        try:
            if page.locator(candidate).first.is_visible(timeout=1800):
                prompt_visible = True
                break
        except Exception:
            continue
    if prompt_visible:
        return {"state": "ready", "detail": (
            "Gemini's prompt editor is available in the saved Chrome profile. "
            "This checks the live UI, not your image quota or Google's future session validity."
        )}
    return {"state": "browser_ready",
            "detail": "Chrome is running but the Gemini editor is not available yet. "
                      "Check the Gemini tab for a sign-in request, error or loading screen."}


def classify_chatgpt_page(page, prompt_selectors: tuple[str, ...]) -> dict[str, str]:
    """Read-only ChatGPT readiness check, without accessing cookies or sending a prompt."""
    from .chatgpt_web import signed_out

    host = urlsplit(str(page.url or "")).hostname or ""
    if host == "auth.openai.com" or signed_out(page):
        return {"state": "needs_login", "detail": (
            "ChatGPT is signed out in the saved Chrome profile. Close this Chrome, "
            "use Connect ChatGPT to sign in through normal Chrome, then start the saved session."
        )}
    for candidate in prompt_selectors:
        try:
            if page.locator(candidate).first.is_visible(timeout=1800):
                return {"state": "ready", "detail": (
                    "ChatGPT's prompt editor is available in the saved Chrome profile. "
                    "This checks the live UI, not your image quota or future session validity."
                )}
        except Exception:
            continue
    return {"state": "browser_ready", "detail": (
        "Chrome is running but the ChatGPT editor is not available yet. "
        "Check the ChatGPT tab for a sign-in request, error or loading screen."
    )}


def _verify_tab(cfg: Config, *, label: str, host: str, login_host: str,
                account: str, start_url: str, classify) -> dict[str, str]:
    endpoint = _gemini_cdp_endpoint(cfg)
    if not cdp_reachable(endpoint):
        return {"state": "disconnected", "detail": "Chrome is not connected. Start the saved browser session."}
    from playwright.sync_api import sync_playwright
    from .worker_profiles import assert_worker_browser
    assert_worker_browser(cfg)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(endpoint, timeout=8000)
            pages = [page for context in browser.contexts for page in context.pages]
            tab = next((page for page in pages
                        if urlsplit(str(page.url or "")).hostname == host), None)
            if tab is None:
                if any(urlsplit(str(page.url or "")).hostname == login_host for page in pages):
                    return {"state": "needs_login", "detail": (
                        f"{account} sign-in is open. Close Chrome and use Connect {label} "
                        "to sign in through normal Chrome instead."
                    )}
                return {"state": "browser_ready", "detail": (
                    f"Chrome is connected, but no {label} tab is open. "
                    f"Open {start_url} in that Chrome profile and check again."
                )}
            return classify(tab)
    except Exception:
        return {"state": "browser_ready", "detail": (
            f"Chrome responded but the {label} UI could not be verified. "
            "Check the browser tab and try again after it finishes loading."
        )}


def verify_gemini_ui(cfg: Config) -> dict[str, str]:
    """Explicit user-initiated check of the Gemini page in an existing Chrome.

    No new browser profile, tabs, navigation, generation prompts or cookie
    operations. Detaching Playwright must not close the existing Chrome.
    """
    selector = str(cfg.get(
        "gemini.selectors.prompt_box",
        'div[contenteditable="true"][role="textbox"], rich-textarea div[contenteditable="true"]'
    ))
    return _verify_tab(cfg, label="Gemini", host="gemini.google.com",
                       login_host="accounts.google.com", account="Google",
                       start_url="https://gemini.google.com/images",
                       classify=lambda tab: classify_gemini_page(tab, selector))


def verify_chatgpt_ui(cfg: Config) -> dict[str, str]:
    """The same read-only check for the ChatGPT tab of the existing Chrome."""
    from .chatgpt_web import prompt_box_selectors

    selectors = prompt_box_selectors(cfg)
    return _verify_tab(cfg, label="ChatGPT", host="chatgpt.com",
                       login_host="auth.openai.com", account="ChatGPT",
                       start_url=backend_url(cfg),
                       classify=lambda tab: classify_chatgpt_page(tab, selectors))


def verify_provider_ui(cfg: Config) -> dict[str, str]:
    return verify_chatgpt_ui(cfg) if provider_name(cfg) == "chatgpt" else verify_gemini_ui(cfg)

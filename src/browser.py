# browser.py - Browser automation utilities for Playwright

from __future__ import annotations

import json
import os
import shutil
import datetime as dt
import sys
import tempfile
from pathlib import Path
from typing import Any

from .config import Config
from .utils import ensure_dir, log, write_json

# ----------------------------------------------------------------------
# Chrome profile discovery
# ----------------------------------------------------------------------

def chrome_user_data_dir() -> Path:
    """Return the default Chrome user data directory for the current platform."""
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "Google" / "Chrome" / "User Data"
    elif sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
    else:
        return Path.home() / ".config" / "google-chrome"


def profile_display_name(user_data: Path, profile: str) -> str:
    """Return the human-readable name of a Chrome profile."""
    try:
        state = json.loads((user_data / "Local State").read_text(encoding="utf-8"))
        cache = ((state.get("profile") or {}).get("info_cache") or {})
        info = cache.get(profile, {})
        return info.get("name") or info.get("gaia_name") or profile
    except Exception:
        return profile


def list_profiles(user_data: Path) -> list[str]:
    """List all profile folders in a Chrome user data directory."""
    return sorted(
        p.name for p in user_data.iterdir()
        if p.is_dir() and (p.name == "Default" or p.name.startswith("Profile"))
    )


def find_profile_by_name(user_data: Path, display_name: str) -> str | None:
    """Resolve a Chrome profile DISPLAY name ('Chirag') to its folder ('Profile 2').

    Also accepts a raw folder name ('Profile 2', 'Default') directly. Checks the
    per-profile Preferences, then Chrome's Local State cache (which knows the
    signed-in account name too).
    """
    want = (display_name or "").strip().lower()
    if not want:
        return None
    for folder in list_profiles(user_data):
        if folder.lower() == want:
            return folder
        if profile_display_name(user_data, folder).strip().lower() == want:
            return folder
    try:
        state = json.loads((user_data / "Local State").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    cache = ((state.get("profile") or {}).get("info_cache") or {})
    for folder, info in cache.items():
        if info.get("is_ephemeral"):
            continue
        names = (info.get("name"), info.get("gaia_name"), info.get("user_name"))
        if any(n and str(n).strip().lower() == want for n in names):
            return folder
    return None


# ----------------------------------------------------------------------
# cookie detection
# ----------------------------------------------------------------------

_COOKIE_RELS = ("Cookies", "Network/Cookies")


def _cookie_files_missing(src: Path, dest: Path) -> bool:
    """True when a previous copy grabbed no session cookies (e.g. Chrome was open)."""
    return any((src / rel).exists() and not (dest / rel).exists() for rel in _COOKIE_RELS)


# ----------------------------------------------------------------------
# Profile copying
# ----------------------------------------------------------------------

KEEP_FILES = (
    "Preferences", "Cookies", "Network/Cookies", "Login Data", "Web Data",
    "History", "Favicons", "Shortcuts", "Top Sites", "Visited Links",
    "QuotaManager", "Browser Metrics", "Shortcuts", "Secure Preferences",
    "Autofill", "AutofillStrikeDatabase", "AutofillProfile", "WebRTCIdentity",
    "UserScripts", "UserScriptsMetadata", "UserScriptsMetadata-v2",
    "Extension Settings", "Extension Rules", "Extension State",
    "Extension Cookies", "Extension Cookies-journal",
)

KEEP_DIRS = (
    "Extension State", "Extension Rules", "Extension Settings",
    "Extension Scripts", "Extension Icons", "Extension Resources",
    "Local Extension Settings", "Session Storage", "Local Storage",
    "Databases", "IndexedDB", "Service Worker", "CacheStorage",
    "ShaderCache", "GPUCache", "Code Cache", "blob_storage",
    "Certificate Transparency", "Origin Bound Certs", "Caches",
)

# heavy/unneeded subfolders inside KEEP_DIRS that are skipped during copy
SKIP_DIRS = (
    "Cache", "Code Cache", "GPUCache", "ShaderCache", "blob_storage",
    "Crashpad", "Service Worker/CacheStorage", "Default/Cache",
    "component_crx_cache", "extensions_crx_cache", "optimization_guide_model_store",
)


def _copy_file(src: Path, dest: Path) -> bool:
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        return True
    except (PermissionError, OSError) as exc:
        log.warning("  skipped locked file %s (%s)", src.name, exc.__class__.__name__)
        return False


def _copy_profile_contents(user_data: Path, profile: str, dest: Path) -> dict[str, Any]:
    """Copy the authenticated bits of a Chrome profile into a Playwright profile dir.

    Skipped: caches, extensions, GPU blobs. Chrome should ideally be closed, but
    locked files (Windows) are skipped gracefully instead of aborting.
    """
    src = user_data / profile
    if not src.exists():
        raise FileNotFoundError(f"Chrome profile not found: {src}")
    dest = ensure_dir(dest or Path.cwd() / ".browser-profile-chrome")
    copy_dir = dest / profile
    ensure_dir(copy_dir)

    copied, skipped = 0, 0
    # root-level state (required for cookie decryption on Windows)
    for root_file in ("Local State", "First Run"):
        if (user_data / root_file).exists():
            copied += _copy_file(user_data / root_file, dest / root_file)

    for rel in KEEP_FILES:
        f = src / rel
        if f.exists() and f.is_file():
            copied += _copy_file(f, copy_dir / rel)
        elif f.exists():
            skipped += 1

    for rel in KEEP_DIRS:
        d = src / rel
        if not d.exists():
            continue
        for item in d.rglob("*"):
            if item.is_file():
                if any(part in SKIP_DIRS for part in item.parts):
                    continue
                if _copy_file(item, copy_dir / item.relative_to(src)):
                    copied += 1
                else:
                    skipped += 1

    info = {
        "source": str(src),
        "dest": str(dest),
        "profile": profile,
        "profile_name": profile_display_name(user_data, profile),
        "files_copied": copied,
        "files_skipped": skipped,
        "copied_at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    write_json(dest / ".profile-copy.json", info)
    log.info("profile copied: %d files (%d skipped) -> %s", copied, skipped, dest)
    return info


def copy_profile(user_data: Path, profile: str = "Default", dest: Path | None = None) -> dict[str, Any]:
    """Refresh a copied profile without retaining stale credentials from another account."""
    user_data = Path(user_data)
    dest = Path(dest or Path.cwd() / ".browser-profile-chrome")
    source_root, target_root = user_data.resolve(), dest.resolve()
    if target_root.is_relative_to(source_root) or source_root.is_relative_to(target_root):
        raise ValueError("A copied profile must not overlap the original Chrome User Data directory")
    ensure_dir(dest.parent)
    with tempfile.TemporaryDirectory(prefix=".profile-refresh-", dir=dest.parent) as temporary:
        prepared = Path(temporary) / "ready"
        info = _copy_profile_contents(user_data, profile, prepared)
        source_profile, copied_profile = user_data / profile, prepared / profile
        essential = ("Preferences", *_COOKIE_RELS)
        if any((source_profile / relative).is_file()
               and not (copied_profile / relative).is_file() for relative in essential) or (
                   (user_data / "Local State").is_file() and not (prepared / "Local State").is_file()):
            raise RuntimeError("Chrome profile refresh missed locked session files; close Chrome or use existing-CDP mode")
        info["dest"] = str(dest)
        write_json(prepared / ".profile-copy.json", info)
        previous = Path(temporary) / "previous"
        existed = dest.exists()
        if existed:
            os.replace(dest, previous)
        try:
            os.replace(prepared, dest)
        except BaseException:
            if existed:
                os.replace(previous, dest)
            raise
    return info


def ensure_chrome_profile(cfg: Config) -> Path | None:
    """Make sure the copied Chrome profile exists; returns its dir (or None)."""
    if not cfg.get("browser.use_chrome_profile", False):
        return None
    dest = cfg.resolve(cfg.get("browser.user_data_dir", ".browser-profile"))
    source = cfg.get("browser.chrome_user_data_dir")
    user_data = Path(source).expanduser() if source else chrome_user_data_dir()
    if not user_data.is_dir():
        raise RuntimeError(f"Chrome User Data directory not found: {user_data}")
    wanted = str(cfg.get("browser.chrome_profile_name", "Default"))
    folder = find_profile_by_name(user_data, wanted)
    if folder is None:
        raise RuntimeError(f"Chrome profile {wanted!r} not found in {user_data}")
    if dest.resolve() == user_data.resolve():
        raise ValueError("The automation profile must be separate from Chrome User Data")
    record = {}
    try:
        record = json.loads((dest / ".profile-copy.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    source_profile = user_data / folder
    matches = (record.get("profile") == folder
               and Path(record.get("source", "")).resolve() == source_profile.resolve())
    if (not matches or cfg.get("browser.recopy_chrome_profile", False)
            or _cookie_files_missing(source_profile, dest / folder)):
        copy_profile(user_data, folder, dest)
    return dest


# ---------------------------------------------------------------------
# launching
# ---------------------------------------------------------------------

def launch_context(pw, cfg: Config, headless: bool = True):
    """Shared persistent context: Amazon scraping + Gemini driving use the same one."""
    cdp_url = (cfg.get("browser.cdp_url") or "").strip()
    if cdp_url:
        cdp_url = _validate_loopback_cdp(cdp_url)
        log.info("attaching to a running Chrome via CDP: %s", cdp_url)
        browser = pw.chromium.connect_over_cdp(cdp_url)
        if not browser.contexts:
            raise RuntimeError("Existing Chrome has no usable browser context")
        ctx = browser.contexts[0]
        return ctx, browser

    profile_dir = cfg.resolve(cfg.get("browser.user_data_dir", ".browser-profile"))
    ensure_dir(profile_dir)
    copied = ensure_chrome_profile(cfg)
    if copied is not None:
        profile_dir = copied

    channel = cfg.get("browser.channel") or None
    use_chrome = bool(cfg.get("browser.use_chrome_profile", False))
    if use_chrome and channel in (None, "", "chromium"):
        channel = "chrome"

    args = [
        "--disable-blink-features=AutomationControlled",
        "--no-sandbox",
        "--disable-features=Translate,OptimizationHints,MediaRouter",
    ]
    args += list(cfg.get("browser.extra_args", []) or [])
    if copied is not None:
        record = json.loads((copied / ".profile-copy.json").read_text(encoding="utf-8"))
        args.append(f"--profile-directory={record['profile']}")
    if cfg.get("browser.headless_new", True) and headless and channel == "chrome":
        args.append("--headless=new")

    kwargs: dict[str, Any] = {
        "headless": headless,
        "viewport": cfg.get("browser.viewport", {"width": 1440, "height": 900}),
        "locale": cfg.get("browser.locale", "en-US"),
        "args": args,
        "ignore_default_args": ["--enable-automation"],
    }
    if cfg.get("browser.user_agent"):
        kwargs["user_agent"] = cfg.get("browser.user_agent")
    if cfg.get("browser.proxy"):
        kwargs["proxy"] = {"server": cfg.get("browser.proxy")}
    if channel:
        kwargs["channel"] = channel

    log.debug("launching %s profile=%s headless=%s", channel or "chromium", profile_dir, kwargs["headless"])
    ctx = pw.chromium.launch_persistent_context(str(profile_dir), **kwargs)
    ctx.add_init_script(
        "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});"
        "window.chrome = window.chrome || { runtime: {} };"
    )
    return ctx, None


# ---------------------------------------------------------------------
# gemini: own Chrome profile
# ---------------------------------------------------------------------

def ensure_gemini_profile(cfg: Config) -> tuple[Path, str] | None:
    """Prepare an isolated copy of the user's OWN signed-in Chrome profile for Gemini.

    Returns (profile_dir, profile_folder), or None when gemini.use_own_chrome_profile
    is disabled. Scraping keeps using browser.user_data_dir - this touches nothing there.
    """
    if not cfg.get("gemini.use_own_chrome_profile", False):
        return None

    dest = cfg.resolve(cfg.get("gemini.user_data_dir", ".browser-profile-gemini"))
    recopy = bool(cfg.get("gemini.recopy_chrome_profile", False))

    override = cfg.get("gemini.chrome_user_data_dir") or cfg.get("browser.chrome_user_data_dir")
    user_data = Path(override).expanduser() if override else chrome_user_data_dir()
    if not user_data or not Path(user_data).exists():
        raise RuntimeError(
            "Could not find a Chrome 'User Data' folder. Set gemini.chrome_user_data_dir "
            "in config.yaml, or set gemini.use_own_chrome_profile to false."
        )
    user_data = Path(user_data)
    if dest.resolve() == user_data.resolve():
        raise ValueError("The Gemini automation profile must be separate from Chrome User Data")

    want = str(cfg.get("gemini.chrome_profile_name", "") or "Default")
    folder = find_profile_by_name(user_data, want)
    if folder is None:
        available = ", ".join(
            f"{p} ({profile_display_name(user_data, p)!r})" for p in list_profiles(user_data)
        )
        raise RuntimeError(
            f"Chrome profile '{want}' not found in {user_data}. Available: {available}. "
            "Set gemini.chrome_profile_name to the name shown in Chrome's profile picker."
        )

    src = user_data / folder
    marker = dest / ".profile-copy.json"
    copy_record = {}
    if marker.exists():
        try:
            copy_record = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    # A copied profile can belong to a different account after config changes.
    profile_matches = (
        copy_record.get("profile") == folder
        and Path(copy_record.get("source", "")).resolve() == src.resolve()
    )
    cookies_missing = _cookie_files_missing(src, dest / folder)
    if dest.exists() and not recopy and not cookies_missing and profile_matches:
        log.debug("using verified copied Chrome profile for Gemini: %s", dest)
        return dest, folder
    if not profile_matches:
        log.info("Gemini profile copy is missing or targets a different account; refreshing")
    if cookies_missing:
        recopy = True   # self-heal: a previous copy missed the session cookies

    log.info("copying own Chrome profile '%s' (%s) for Gemini from %s", want, folder, user_data)
    copy_profile(user_data, folder, dest)
    if _cookie_files_missing(src, dest / folder):
        log.warning(
            "cookie files could not be copied (Chrome is probably running). Close ALL Chrome "
            "windows and run again, or log in once with: python run.py login --gemini"
        )
    return dest, folder


# ---------------------------------------------------------------------
# Gemini: real Chrome with the configured signed-in profile
# ---------------------------------------------------------------------

def _gemini_cdp_endpoint(cfg: Config) -> str:
    """Only attach to a pre-existing local Chrome debugging endpoint."""
    endpoint = str(cfg.get("gemini.cdp_url") or cfg.get("browser.cdp_url") or "").strip()
    if not endpoint:
        raise RuntimeError(
            "Gemini existing-Chrome mode requires gemini.cdp_url, for example "
            "http://127.0.0.1:9222. The already running Chrome must expose CDP. "
            "Chrome 136+ does not enable debugging for the default User Data directory."
        )
    return _validate_loopback_cdp(endpoint)


def _validate_loopback_cdp(endpoint: str) -> str:
    from urllib.parse import urlsplit

    parsed = urlsplit(endpoint)
    if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
            or parsed.username or parsed.password or not parsed.port
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError(
            "Gemini CDP endpoint must be a loopback HTTP URL with a port, "
            "for example http://127.0.0.1:9222"
        )
    return endpoint


def launch_gemini_context(pw, cfg: Config, headless: bool = True):
    """Attach to existing Chrome, or launch an explicitly selected isolated profile."""
    mode = str(cfg.get("gemini.browser_mode", "existing")).strip().lower()
    if mode == "existing":
        endpoint = _gemini_cdp_endpoint(cfg)
        try:
            browser = pw.chromium.connect_over_cdp(endpoint, timeout=10000)
        except Exception as exc:
            raise RuntimeError(
                f"Unable to attach to existing Chrome at {endpoint}. "
                "No new Chrome was launched. Open Chrome with an authorized "
                "debugging connection enabled, or choose gemini.browser_mode: isolated "
                "to explicitly use a separate automation profile."
            ) from exc
        if not browser.contexts:
            raise RuntimeError("Existing Chrome has no usable browser context.")
        log.info("Attached to existing running Chrome at %s; no browser launched", endpoint)
        return browser.contexts[0], browser
    if mode != "isolated":
        raise ValueError(f"Unknown gemini.browser_mode: {mode!r}; use existing or isolated")

    prepared = ensure_gemini_profile(cfg)
    if prepared is None:
        dest = cfg.resolve(cfg.get("gemini.user_data_dir", ".browser-profile-gemini"))
        ensure_dir(dest)
        folder = "Default"
    else:
        dest, folder = prepared
    channel = cfg.get("gemini.chrome_channel") or "chrome"
    args = [
        f"--profile-directory={folder}",
        "--disable-features=Translate,OptimizationHints,MediaRouter",
    ]
    args.extend(list(cfg.get("browser.extra_args", []) or []))

    kwargs: dict[str, Any] = {
        "headless": headless,
        "viewport": cfg.get("browser.viewport", {"width": 1440, "height": 900}),
        "locale": cfg.get("browser.locale", "en-US"),
        "args": args,
    }
    if cfg.get("browser.user_agent"):
        kwargs["user_agent"] = cfg.get("browser.user_agent")
    if cfg.get("browser.proxy"):
        kwargs["proxy"] = {"server": cfg.get("browser.proxy")}
    executable = cfg.get("gemini.chrome_executable_path")
    if executable:
        kwargs["executable_path"] = executable
    else:
        kwargs["channel"] = channel

    log.info("Gemini Chrome profile: %s (folder %s), isolated at %s", 
             cfg.get("gemini.chrome_profile_name"), folder, dest)
    ctx = pw.chromium.launch_persistent_context(str(dest), **kwargs)
    return ctx, None


def session_report(ctx) -> dict[str, Any]:
    """Which accounts are actually signed in inside this profile?"""
    report: dict[str, Any] = {"google": False, "amazon": False, "google_accounts": 0}
    try:
        cookies = ctx.cookies()
        if not cookies:
            return report
        names = {(c.get("domain", ""), c.get("name", "")) for c in cookies}
        report["google"] = any("SID" == n or "__Secure-1PSID" == n for _d, n in names)
        report["amazon"] = any(n in ("session-id", "at-main") for _d, n in names)
        report["google_accounts"] = len({c.get("domain") for c in cookies if "google" in c.get("domain", "")})
    except Exception:  # noqa: BLE001
        return report
    return report

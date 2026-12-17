"""Server-owned isolation for user-specific Chrome sessions.

The configuration maps internal user IDs to unique loopback ports. Never take a
browser endpoint, profile path, or owner from a generation request.
"""
from __future__ import annotations

import copy
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from .config import Config, ConfigError
from .utils import direct_child


def worker_mode(cfg: Config) -> str:
    return cfg.get("api.worker_mode", "shared")


def topology(cfg: Config) -> tuple:
    """These host-managed settings cannot change while the scheduler is live."""
    return (worker_mode(cfg), cfg.get("api.max_workers", 1),
            cfg.get("api.max_parallel_tabs", 8),
            cfg.get("api.worker_profile_root", ".browser-profile-workers"),
            copy.deepcopy(cfg.get("api.worker_profiles", {})))


def validate_worker_settings(cfg: Config) -> None:
    mode = worker_mode(cfg)
    count = cfg.get("api.max_workers", 1)
    budget = cfg.get("api.max_parallel_tabs", 8)
    profiles = cfg.get("api.worker_profiles", {})
    if mode not in ("shared", "dedicated"):
        raise ConfigError("api.worker_mode must be shared or dedicated.")
    if type(count) is not int or not 1 <= count <= 3 or (mode == "shared" and count != 1):
        raise ConfigError("api.max_workers must be 1 in shared mode or 1 to 3 in dedicated mode.")
    if type(budget) is not int or not count <= budget <= 24:
        raise ConfigError("api.max_parallel_tabs must be between max_workers and 24.")
    if not isinstance(profiles, dict) or any(
            not isinstance(uid, str) or not re.fullmatch(r"[0-9a-f]{32}", uid)
            or type(port) is not int or not 1024 <= port <= 65535
            for uid, port in profiles.items()):
        raise ConfigError("api.worker_profiles must map internal user IDs to unique local ports (1024-65535).")
    if len(set(profiles.values())) != len(profiles):
        raise ConfigError("Dedicated worker CDP ports must be unique.")
    if mode == "dedicated":
        if cfg.get("gemini.browser_mode", "existing") != "existing":
            raise ConfigError("Dedicated workers require gemini.browser_mode: existing.")
        legacy_port = urlsplit(str(cfg.get("gemini.cdp_url", "http://127.0.0.1:9222"))).port
        scraper_port = urlsplit(str(cfg.get("browser.cdp_url") or "")).port
        if any(port in (legacy_port, scraper_port) for port in profiles.values()) and not getattr(cfg, "_worker_bound", False):
            raise ConfigError("Worker ports must differ from the shared and scraper CDP ports.")
        if cfg.get("sheet.enabled", True) and cfg.get("sheet.backend", "csv") == "gspread":
            raise ConfigError("Dedicated workers require seller-local CSV tracking; shared spreadsheet tracking is unsupported.")
        _profile_root(cfg)


def _profile_root(cfg: Config) -> Path:
    from .browser import chrome_user_data_dir
    configured = cfg.get("api.worker_profile_root", ".browser-profile-workers")
    if not isinstance(configured, str) or not configured.strip():
        raise ConfigError("api.worker_profile_root must be a nonempty directory path.")
    raw = cfg.resolve(configured)
    if raw.is_symlink() or getattr(raw, "is_junction", lambda: False)():
        raise ConfigError("Worker profile root cannot be a symlink or junction.")
    root = raw.resolve()
    output = cfg.resolve(cfg.get("output.root", "output")).resolve()
    other = [output, chrome_user_data_dir().resolve(),
             cfg.resolve(cfg.get("browser.user_data_dir", ".browser-profile")).resolve()]
    if not getattr(cfg, "_worker_bound", False):
        other.append(cfg.resolve(cfg.get("gemini.user_data_dir", ".browser-profile-gemini")).resolve())
    if any(root == p or root.is_relative_to(p) or p.is_relative_to(root) for p in other):
        raise ConfigError("Worker profiles must be separate from outputs, personal Chrome and other browser profiles.")
    return root


def worker_config(cfg: Config, user_id: str) -> Config:
    if worker_mode(cfg) == "shared":
        return cfg
    port = cfg.get("api.worker_profiles", {}).get(user_id)
    if port is None:
        raise ValueError("No dedicated provider browser is assigned to this user. Contact an administrator.")
    profile = direct_child(_profile_root(cfg), user_id)
    scoped = Config(copy.deepcopy(cfg.data), cfg.path).set_out_folder(cfg.out_folder)
    scoped.seller_id = cfg.seller_id
    scoped._worker_bound = True
    scoped.data.setdefault("gemini", {}).update(user_data_dir=str(profile), cdp_url=f"http://127.0.0.1:{port}")
    cap = cfg.get("api.max_parallel_tabs", 8) // cfg.get("api.max_workers", 1)
    for provider, default in (("gemini", 8), ("chatgpt", 7)):
        scoped.data.setdefault(provider, {})["parallel_tabs"] = min(cap, int(cfg.get(f"{provider}.parallel_tabs", default)))
    return scoped


def assert_worker_browser(cfg: Config) -> None:
    """Fail closed if another local process owns the configured debugger port.

    Matching the listening PID, Chrome command line and exact dedicated
    user-data directory prevents jobs attaching to a different user's browser.
    """
    if not getattr(cfg, "_worker_bound", False):
        if worker_mode(cfg) == "dedicated":
            raise RuntimeError("Dedicated mode requires a user-assigned provider browser. Use User management on the server.")
        return
    import psutil
    from .gemini_session import dedicated_profile_dir
    port = urlsplit(cfg.get("gemini.cdp_url")).port
    profile = os.path.normcase(str(dedicated_profile_dir(cfg)))
    try:
        listeners = [c for c in psutil.net_connections(kind="tcp")
                     if c.status == psutil.CONN_LISTEN and c.laddr.port == port]
        pids = {c.pid for c in listeners}
        if not listeners or len(pids) != 1 or None in pids or any(
                c.laddr.ip != "127.0.0.1" for c in listeners):
            raise ValueError("not an exclusive IPv4 loopback listener")
        proc = psutil.Process(next(iter(pids)))
        args = proc.cmdline()
        dirs = [a.split("=", 1)[1] for a in args if a.startswith("--user-data-dir=")]
        ports = [a.split("=", 1)[1] for a in args if a.startswith("--remote-debugging-port=")]
        if (proc.name().lower() not in {"chrome.exe", "chrome", "google-chrome", "google-chrome-stable"}
                or len(dirs) != 1 or os.path.normcase(str(Path(dirs[0]).resolve())) != profile
                or ports != [str(port)]):
            raise ValueError("debugger owner does not match the assigned Chrome profile")
    except (psutil.Error, OSError, ValueError) as exc:
        raise RuntimeError("Dedicated Chrome is unavailable or the debugging port belongs to another process. "
                           "Start the assigned profile from User management on the server.") from exc

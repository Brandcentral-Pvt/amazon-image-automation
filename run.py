#!/usr/bin/env python3
"""CLI entry point.

  python run.py login                       # sign in normally using installed Chrome
  python run.py scrape  --asins asins.txt   # crawl + download base images
  python run.py generate --asins asins.txt  # build prompts + generate the 8 images
  python run.py clean   --asins asins.txt   # watermark-clean already-generated images
  python run.py all     --asins asins.txt   # full pipeline
  python run.py one     --asin B0XXXXXXXX   # single ASIN, full pipeline
  python run.py serve --lan-ip 192.168.0.226  # secure LAN dashboard and API
  python run.py probe [--interactive]       # dump Gemini page diagnostics (fix selectors from data)

Handy flags: --dry-run (prompts only, no Gemini calls) --headed (watch the browser)
             --force (regenerate finished slots) --limit 5 --config other.yaml
             --out seller-a (write output/seller-a/<ASIN>) --notes "..." --slots id1,id2
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.config import ConfigError, load_config            # noqa: E402
from src.utils import (PROJECT_ROOT, log, parse_asin_list, read_asins,  # noqa: E402
                       setup_logging, validate_asin)


def _config(args):
    cfg = load_config(args.config)
    if args.headed:
        cfg.data.setdefault("browser", {})["headless"] = False
    out = getattr(args, "out", "") or ""
    if out:
        cfg.set_out_folder(out)
    return cfg


_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _lan_ipv4s() -> list[str]:
    """Best-effort IPv4 addresses other LAN devices can use for this computer."""
    import socket

    addresses: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.append(info[4][0])
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("8.8.8.8", 80))
            addresses.append(probe.getsockname()[0])
    except OSError:
        pass
    return list(dict.fromkeys(ip for ip in addresses if ip and not ip.startswith("127.")))


def _bind_values(args, cfg, section: str, default_port: int) -> tuple[str, int]:
    host = str(args.host or cfg.get(f"{section}.host", "127.0.0.1"))
    port = int(args.port if args.port is not None else cfg.get(f"{section}.port", default_port))
    return host, port


def _print_network_hint(host: str, port: int, dashboard_port: int | None = None) -> None:
    if host in _LOOPBACK:
        print(f"  Local URL: http://127.0.0.1:{port}")
        return
    print(f"  Bind address: http://{host}:{port}")
    addresses = _lan_ipv4s()
    for ip in addresses:
        print(f"  Network URL: http://{ip}:{port}")
    if dashboard_port:
        print("  Remote sign-in requires a trusted HTTPS reverse proxy.")
        print("  Set the exact HTTPS dashboard origin in api.allowed_origins if using a separate origin.")


def _asins(args) -> list[str]:
    items: list[str] = []
    if getattr(args, "asin", None):
        items.append(validate_asin(args.asin))
    if getattr(args, "asins", None):
        items += read_asins(args.asins)
        source = Path(args.asins)
        raw = source.read_text(encoding="utf-8") if source.is_file() else args.asins
        raw = "\n".join(line.split("#", 1)[0] for line in raw.splitlines())
        for token in re.split(r"[\s,;]+", raw):
            if token and len(parse_asin_list(token)) != 1:
                raise ValueError(f"Invalid ASIN input: {token[:80]!r}")
    if not items:
        raise ValueError("Provide --asin or --asins <file|list>")
    seen, out = set(), []
    for a in items:
        if a not in seen:
            seen.add(a)
            out.append(a)
    if getattr(args, "limit", 0) < 0:
        raise ValueError("--limit cannot be negative")
    if getattr(args, "limit", 0):
        out = out[: args.limit]
    return out


def _provider_label(cfg) -> str:
    from src.backends import provider_name

    return "ChatGPT" if provider_name(cfg) == "chatgpt" else "Gemini"


def cmd_login(args) -> int:
    from src.backends import backend_url
    from src.gemini_session import open_normal_login

    cfg = _config(args)
    profile = open_normal_login(cfg)
    print(f"Installed Google Chrome opened with persistent profile: {profile}")
    if _provider_label(cfg) == "ChatGPT":
        print(f"Sign in to ChatGPT at {backend_url(cfg)} in that normal browser window.")
    else:
        print("Sign in to Google and open Gemini in that normal browser window.")
    print("Close ALL windows using this dedicated profile after sign-in.")
    print("Then run: python run.py browser-start")
    print("The profile is reused across runs. The site may still require reauthentication.")
    return 0


def cmd_browser_start(args) -> int:
    from src.gemini_session import open_automation_chrome

    cfg = _config(args)
    profile, launched = open_automation_chrome(cfg)
    print(f"{'Started' if launched else 'Reusing'} Chrome for {_provider_label(cfg)} with profile: {profile}")
    print("Run: python run.py browser-status")
    print("Chrome stays open after generation finishes.")
    return 0


def cmd_browser_status(args) -> int:
    from src.gemini_session import browser_status

    result = browser_status(_config(args))
    print(json.dumps(result, indent=2))
    if not result["cdp_reachable"]:
        print("Close the normal sign-in Chrome, then run: python run.py browser-start")
    return 0


def cmd_scrape(args) -> int:
    from src.pipeline import Pipeline

    cfg = _config(args)
    requested = _asins(args)
    products = Pipeline(cfg, args.dry_run, args.force).scrape(requested)
    failed = sorted(a for a in requested if a not in products or products[a].scrape_status != "ok")
    if failed:
        log.error("scrape failed for %d ASIN(s): %s", len(failed), ", ".join(failed))
        return 1
    return 0


def cmd_generate(args) -> int:
    from src.pipeline import Pipeline

    cfg = _config(args)
    requested = _asins(args)
    selected = [value.strip() for value in args.slots.split(",")] if args.slots else None
    stats = Pipeline(cfg, args.dry_run, args.force).generate(requested, only_slots=selected, extra_notes=args.notes or "")
    log.info("done: %s", stats)
    return 0 if not stats.get("failed") and stats.get("ok", 0) == len(requested) else 1


def cmd_clean(args) -> int:
    """Reconcile cleanup with image hashes and manual review state."""
    from src.utils import operation_lock
    from src.wm_clean import clean_bundle

    cfg = _config(args)
    asins = _asins(args)
    failed = 0
    with operation_lock(cfg):
        for asin in asins:
            result = clean_bundle(cfg.asin_dir(asin), cfg)
            log.info("%s cleanup: %s", asin, result)
            failed += result["failed"]
    return int(bool(failed))


def cmd_auto(args) -> int:
    """Single-command workflow: auto-start Chrome (if needed) + scrape + generate.
    
    This handles the browser lifecycle automatically:
    1. Checks if Chrome is already running with CDP on 127.0.0.1:9222
    2. If not, launches Chrome with the dedicated profile and remote debugging
    3. Waits for CDP to be ready
    4. Runs the full pipeline (scrape + generate)
    5. Leaves Chrome running for subsequent runs
    
    Use --keep-browser-open=false to close Chrome after completion.
    """
    from src.gemini_session import open_automation_chrome, cdp_reachable
    from src.pipeline import Pipeline
    from src.utils import log
    
    cfg = _config(args)
    requested = _asins(args)
    
    # Ensure we're in existing browser mode
    if cfg.get("gemini.browser_mode", "existing") != "existing":
        log.error("auto command requires gemini.browser_mode: existing")
        return 1
    
    endpoint = cfg.get("gemini.cdp_url", "http://127.0.0.1:9222")
    
    # Check if Chrome is already running with CDP
    if not cdp_reachable(endpoint):
        log.info("No Chrome with CDP detected at %s. Starting...", endpoint)
        try:
            profile, launched = open_automation_chrome(cfg)
            if not launched:
                log.error("Chrome was not started. Check that no other Chrome is using the profile.")
                return 1
            log.info("Chrome started with profile: %s", profile)
        except Exception as exc:
            log.error("Failed to start Chrome: %s", exc)
            return 1
    else:
        log.info("Reusing existing Chrome at %s", endpoint)
    
    # Run the full pipeline
    try:
        stats = Pipeline(cfg, args.dry_run, args.force).run(requested, extra_notes=args.notes or "")
        log.info("done: %s", stats)
        return 0 if not stats.get("failed") and stats.get("ok", 0) == len(requested) else 1
    except Exception as exc:
        log.error("Pipeline failed: %s", exc)
        return 1


def cmd_all(args) -> int:
    from src.pipeline import Pipeline

    cfg = _config(args)
    requested = _asins(args)
    stats = Pipeline(cfg, args.dry_run, args.force).run(requested, extra_notes=args.notes or "")
    log.info("done: %s", stats)
    return 0 if not stats.get("failed") and stats.get("ok", 0) == len(requested) else 1


def cmd_status(args) -> int:
    from src.bot_commands import cmd_status as status

    cfg = _config(args)
    rows = [status(asin, cfg) for asin in _asins(args)]
    print(json.dumps(rows[0] if len(rows) == 1 else rows, ensure_ascii=False, indent=2))
    return int(any(row.get("error") for row in rows))


def cmd_health(args) -> int:
    """Comprehensive system health check for Gemini generation workflow.
    
    Checks:
    1. Config file exists and is valid
    2. Chrome profile is accessible
    3. CDP endpoint is reachable
    4. Gemini UI is ready (logged in, editor available)
    5. Required directories exist
    6. Playwright is installed
    """
    from src.gemini_session import browser_status, verify_provider_ui
    import subprocess
    import sys
    
    cfg = _config(args)
    
    print("=== System Health Check ===\n")
    
    # 1. Config validation
    print("1. Config file:")
    loaded_config = cfg.path
    config_path = (Path(args.config) if getattr(args, "config", None)
                   else loaded_config or (PROJECT_ROOT / "config.yaml"))
    if loaded_config and loaded_config.exists():
        print(f"   [OK] Config loaded from {loaded_config}")
        if loaded_config.name == "config.example.yaml":
            print("   [WARN] Using config.example.yaml fallback. Copy it to config.yaml")
            print("          to customize paths, marketplace, or profile settings.")
        try:
            cfg.validate()
            print("   [OK] Config validation passed")
        except Exception as exc:
            print(f"   [FAIL] Config validation failed: {exc}")
    else:
        print(f"   [FAIL] config.yaml NOT FOUND at {config_path}")
        print("      Run: cp config.example.yaml config.yaml")
    
    # 2. Chrome profile
    print("\n2. Chrome Profile:")
    try:
        profile = cfg.resolve(cfg.get("gemini.user_data_dir", ".browser-profile-gemini")).expanduser()
        if profile.exists():
            print(f"   [OK] Profile exists: {profile}")
            # Check for key files
            for key_file in ["Preferences", "Cookies", "Local State"]:
                if (profile / key_file).exists():
                    print(f"     [OK] {key_file} present")
                else:
                    print(f"     [WARN] {key_file} missing")
        else:
            print(f"   [FAIL] Profile NOT FOUND: {profile}")
            print("      Run: python run.py login")
    except Exception as exc:
        print(f"   [FAIL] Profile check failed: {exc}")
    
    # 3. CDP endpoint
    print("\n3. CDP Endpoint:")
    try:
        status_result = browser_status(cfg)
        print(f"   Endpoint: {status_result['cdp_endpoint']}")
        print(f"   Profile:  {status_result['profile']}")
        if status_result['cdp_reachable']:
            print("   [OK] CDP reachable")
        else:
            print("   [FAIL] CDP NOT reachable")
            print("      Run: python run.py browser-start")
    except Exception as exc:
        print(f"   [FAIL] CDP check failed: {exc}")
    
    # 4. Playwright
    print("\n4. Playwright:")
    try:
        result = subprocess.run([sys.executable, "-m", "playwright", "--version"], 
                               capture_output=True, text=True, timeout=10)
        if result.returncode == 0:
            print(f"   [OK] Playwright: {result.stdout.strip()}")
        else:
            print(f"   [FAIL] Playwright not working: {result.stderr}")
    except Exception as exc:
        print(f"   [FAIL] Playwright check failed: {exc}")
    
    # 5. Directories
    print("\n5. Required Directories:")
    for name, path_key in [
        ("Output", "output.root"),
        ("Scraper profile", "browser.user_data_dir"),
        ("Gemini profile", "gemini.user_data_dir"),
        ("Logs", None),  # implicit
    ]:
        if path_key:
            path = cfg.resolve(cfg.get(path_key, "")).expanduser()
            exists = path.exists()
            print(f"   {name}: {'[OK]' if exists else '[FAIL]'} {path}")
        else:
            logs_dir = PROJECT_ROOT / "logs"
            exists = logs_dir.exists()
            print(f"   Logs: {'[OK]' if exists else '[FAIL]'} {logs_dir}")
    
    # 6. Optional: full UI verification of the selected provider
    if args.deep:
        label = _provider_label(cfg)
        print(f"\n6. {label} UI Verification (deep check):")
        try:
            ui_result = verify_provider_ui(cfg)
            print(f"   State: {ui_result['state']}")
            print(f"   Detail: {ui_result['detail']}")
            if ui_result['state'] == 'ready':
                print(f"   [OK] {label} ready for generation")
            elif ui_result['state'] == 'needs_login':
                print(f"   [FAIL] {label} sign-in required")
                print("      Close this Chrome, then run: python run.py login")
            else:
                print("   [WARN] Browser connected but UI state uncertain")
        except Exception as exc:
            print(f"   [FAIL] UI verification failed: {exc}")
    
    print("\n=== Health Check Complete ===")
    return 0


def cmd_api(args) -> int:
    """Start the API server for the web dashboard.

    The default bind is loopback only. Use ``--host 0.0.0.0`` (or
    ``api.host: 0.0.0.0`` in config.yaml) to expose it to the LAN. Every
    request still requires an individual authenticated session. Remote access requires HTTPS; run behind a
    reverse proxy with TLS. For local development, this command starts the
    server in the foreground.
    """
    import uvicorn
    from src.api_server import create_app
    
    cfg = _config(args)
    cfg.validate()
    cfg.out_root().mkdir(parents=True, exist_ok=True)
    host, port = _bind_values(args, cfg, "api", 8000)
    dashboard_port = int(cfg.get("dashboard.port", 5173))
    cfg.data.setdefault("api", {})["host"] = host
    cfg.data.setdefault("api", {})["port"] = port
    
    print(f"Starting API server on http://{host}:{port}")
    _print_network_hint(host, port, dashboard_port)
    print("Press Ctrl+C to stop")
    
    app = create_app(config_loader=lambda: cfg, start_worker=True)
    uvicorn.run(app, host=host, port=port, workers=1, log_level="info",
                proxy_headers=True, forwarded_allow_ips="127.0.0.1")
    return 0


def cmd_serve(args) -> int:
    """Serve the production workspace through a private, verified HTTPS gateway."""
    from src.lan import LanSettings, serve_lan

    if args.out or args.headed or args.dry_run or args.force or args.limit or args.notes or args.asins or args.asin:
        raise ValueError("The serve command uses saved server configuration, not generation flags.")
    cfg = _config(args)
    settings = LanSettings(
        args.lan_ip,
        args.https_port,
        args.api_port if args.api_port is not None else int(cfg.get("api.port", 8000)),
    )
    return serve_lan(cfg, settings, caddy_executable=args.caddy)


def cmd_dashboard(args) -> int:
    """Start the frontend dashboard development server.

    Requires the API server to be running first (python run.py api).
    Use ``--host 0.0.0.0`` (or ``dashboard.host: 0.0.0.0`` in config.yaml)
    to open the dashboard from other devices on the LAN.
    """
    import subprocess
    import os
    import shutil

    frontend_dir = PROJECT_ROOT / "frontend"
    if not frontend_dir.exists():
        print(f"Frontend directory not found at {frontend_dir}")
        return 1
    cfg = _config(args)
    host, port = _bind_values(args, cfg, "dashboard", 5173)

    npm_cmd = shutil.which("npm") or shutil.which("npm.cmd")
    if not npm_cmd:
        print("Node.js/npm was not found on PATH.")
        print("Install Node.js 22.12 or newer, reopen the terminal, then retry:")
        print("  python run.py dashboard")
        return 2

    # Check if node_modules exists
    if not (frontend_dir / "node_modules").exists():
        print("Installing frontend dependencies...")
        lock = frontend_dir / "package-lock.json"
        install = [npm_cmd, "ci"] if lock.exists() else [npm_cmd, "install"]
        result = subprocess.run(install, cwd=frontend_dir)
        if result.returncode != 0:
            print("Failed to install frontend dependencies.")
            return 1
    
    print(f"Starting dashboard on http://{host}:{port}")
    _print_network_hint(host, port)
    print("Press Ctrl+C to stop")
    environment = {
        **os.environ,
        "VITE_API_PROXY": f"http://127.0.0.1:{int(cfg.get('api.port', 8000))}",
    }
    
    try:
        subprocess.run([npm_cmd, "run", "dev", "--", "--host", host, "--port", str(port)],
                       cwd=frontend_dir, check=True, env=environment)
    except subprocess.CalledProcessError:
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


def cmd_probe(args) -> int:
    """Open a Gemini page in the persistent profile and dump page diagnostics.

    Writes logs/gemini/probe_*.{json,html,png}: every button/file input/
    contenteditable on the live page + screenshot (buttons include a truncated
    outerHTML so exact XPaths can be derived). With --steps, one tagged dump per
    UI action is captured (step_1_home, step_2_attach, step_3_model_picker,
    step_4_aspect, step_5_image) - use --interactive (headed) and click the
    element named in each step so its menu is open when the dump is taken.
    All dumps are merged into logs/gemini/selectors.suggested.yaml, a ready-to-
    review mapping of gemini.selectors.* keys to concrete selectors for THIS page.
    Use --url to probe a specific page, e.g. --url https://gemini.google.com/images
    """
    import yaml

    from src.gemini_web import GeminiWeb
    from src.utils import operation_lock
    from src.gemini_web import suggest_selectors

    cfg = _config(args)
    if args.url:
        cfg.data.setdefault("gemini", {})["url"] = args.url
        cfg.validate()
    headless = bool(cfg.get("browser.headless", False)) and not args.interactive
    log.info("Probe reports include page HTML and screenshots. Keep logs/gemini private.")
    with operation_lock(cfg), GeminiWeb(cfg, headless=headless) as gem:
        reports = [gem.dump_diagnostics("probe")]
        log.info("probe: url=%s image_count=%s buttons=%d -> %s",
                 reports[0].get("url"), reports[0].get("image_count"),
                 len(reports[0].get("buttons") or []), reports[0].get("json"))
        if getattr(args, "steps", False):
            reports += gem.capture_steps(interactive=args.interactive)
        elif args.interactive:
            log.info("interactive: click around in the browser window, then press Enter here")
            try:
                input("Press Enter to dump the final report... ")
            except EOFError:
                pass
            reports.append(gem.dump_diagnostics("probe_final"))

    # merge all step dumps -> suggested selectors for this page
    merged: dict[str, list] = {"buttons": [], "file_inputs": [], "contenteditables": []}
    for r in reports:
        for k in merged:
            merged[k] += r.get(k) or []
    ratio = str(cfg.get("gemini.aspect_ratio", "3:4") or "3:4")
    sugg = suggest_selectors(merged, ratio=ratio)
    out_dir = PROJECT_ROOT / "logs" / "gemini"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "selectors.suggested.yaml"
    header = ("# Auto-generated by `run.py probe --steps` - candidates for gemini.selectors.*,\n"
              "# derived from the live DOM of the probed page. Review each entry against the\n"
              "# step_*.json/html dumps (or derive exact XPaths from each button's 'html' field),\n"
              "# then paste the winners into config.yaml under gemini.selectors.\n")
    body = yaml.safe_dump({"gemini": {"selectors": sugg}}, sort_keys=True, allow_unicode=True)
    out_path.write_text(header + body, encoding="utf-8")
    log.info("suggested selectors for %s -> %s (%d action keys)",
             cfg.get("gemini.url"), out_path, len(sugg))
    return 0


def _common(sp: argparse.ArgumentParser) -> None:
    """Flags usable before OR after the subcommand (SUPPRESS keeps the global value)."""
    sp.add_argument("--config", default=argparse.SUPPRESS)
    sp.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    sp.add_argument("--headed", action="store_true", default=argparse.SUPPRESS)
    sp.add_argument("--force", action="store_true", default=argparse.SUPPRESS)
    sp.add_argument("--limit", type=int, default=argparse.SUPPRESS)
    sp.add_argument("--notes", default=argparse.SUPPRESS)
    sp.add_argument("--out", default=argparse.SUPPRESS,
                    help="write under output/<folder>/<ASIN> (one safe folder name)")
    sp.add_argument("--asins", default=argparse.SUPPRESS)
    sp.add_argument("--asin", default=argparse.SUPPRESS)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Amazon ASIN -> eight Gemini PNG panels with separate manual review")
    _common(p)
    p.set_defaults(config=None, dry_run=False, headed=False, force=False, limit=0,
                   notes="", asins=None, asin=None, out="")
    sub = p.add_subparsers(dest="cmd", required=True)

    _common(sub.add_parser("login", help="open normal installed Chrome to sign in to the selected provider (Gemini or ChatGPT)"))
    _common(sub.add_parser("browser-start", help="start attachable Chrome with that same dedicated profile"))
    _common(sub.add_parser("browser-status", help="check local Chrome debugger availability without accessing cookies"))

    for name, helptext in (("scrape", "crawl products + download base images"),
                           ("generate", "build prompts + generate 8 images"),
                           ("all", "scrape + generate")):
        stage = sub.add_parser(name, help=helptext)
        _common(stage)
        if name == "generate":
            stage.add_argument("--slots", help="comma-separated canonical slot IDs to generate")

    _common(sub.add_parser("one", help="single ASIN, full pipeline"))
    _common(sub.add_parser("clean", help="clean recorded generated images and invalidate changed approvals"))
    _common(sub.add_parser("status", help="show technical completion and manual review separately"))
    
    health_sp = sub.add_parser("health", help="comprehensive system health check")
    _common(health_sp)
    health_sp.add_argument("--deep", action="store_true",
                           help="also verify the selected provider's UI readiness (requires Chrome running with CDP)")

    _common(sub.add_parser("auto", help="single-command: auto-start Chrome + scrape + generate (full workflow)"))

    api_sp = sub.add_parser("api", help="start the local API server for the web dashboard")
    _common(api_sp)
    api_sp.add_argument("--host", default=None, help="bind address (default: api.host or 127.0.0.1; use 0.0.0.0 for LAN)")
    api_sp.add_argument("--port", type=int, default=None, help="API server port (default: api.port or 8000)")

    serve_sp = sub.add_parser("serve", help="build and serve the workspace over trusted private-LAN HTTPS")
    serve_sp.add_argument("--config", default=argparse.SUPPRESS, help="path to configuration YAML")
    serve_sp.add_argument("--lan-ip", required=True, help="confirmed private IPv4 address of this computer")
    serve_sp.add_argument("--https-port", type=int, default=8443, help="HTTPS gateway port (default: 8443)")
    serve_sp.add_argument("--api-port", type=int, default=None, help="loopback API port (default: api.port or 8000)")
    serve_sp.add_argument("--caddy", default=None, help="path to Caddy 2 executable (default: locate caddy on PATH)")

    dashboard_sp = sub.add_parser("dashboard", help="start the frontend dashboard dev server")
    _common(dashboard_sp)
    dashboard_sp.add_argument("--host", default=None, help="bind address (default: dashboard.host or 127.0.0.1; use 0.0.0.0 for LAN)")
    dashboard_sp.add_argument("--port", type=int, default=None, help="Dashboard server port (default: dashboard.port or 5173)")

    sp = sub.add_parser("probe", help="dump Gemini page diagnostics + suggested selectors (for /images etc.)")
    _common(sp)
    sp.add_argument("--interactive", action="store_true",
                    help="headed: click around in the browser, press Enter between dumps")
    sp.add_argument("--url", default=None,
                    help="Gemini HTTPS URL to probe (default: gemini.url)")
    sp.add_argument("--steps", action="store_true",
                    help="capture one tagged dump per UI action (home/attach/model picker/aspect/image)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(log_file=PROJECT_ROOT / "logs/run.log")

    try:
        if args.cmd == "login":
            return cmd_login(args)
        if args.cmd == "browser-start":
            return cmd_browser_start(args)
        if args.cmd == "browser-status":
            return cmd_browser_status(args)
        if args.cmd == "scrape":
            return cmd_scrape(args)
        if args.cmd == "generate":
            return cmd_generate(args)
        if args.cmd in ("all", "one"):
            return cmd_all(args)
        if args.cmd == "clean":
            return cmd_clean(args)
        if args.cmd == "status":
            return cmd_status(args)
        if args.cmd == "probe":
            return cmd_probe(args)
        if args.cmd == "health":
            return cmd_health(args)
        if args.cmd == "auto":
            return cmd_auto(args)
        if args.cmd == "api":
            return cmd_api(args)
        if args.cmd == "serve":
            return cmd_serve(args)
        if args.cmd == "dashboard":
            return cmd_dashboard(args)
    except KeyboardInterrupt:
        log.warning("interrupted")
        return 130
    except ModuleNotFoundError as exc:
        if "playwright" in str(exc):
            log.error("Playwright is not installed. Run:\n"
                      "  pip install -r requirements.txt\n"
                      "  python -m playwright install chromium")
            return 2
        log.error("missing dependency: %s", exc)
        return 2
    except (ValueError, FileNotFoundError, ConfigError) as exc:
        log.error("input error: %s", exc)
        return 2
    except Exception:  # noqa: BLE001
        log.error("fatal:\n%s", traceback.format_exc())
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

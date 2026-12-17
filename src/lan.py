"""Run the production React build and loopback API behind one LAN-only TLS endpoint.

Caddy is an explicit host prerequisite. This launcher never disables certificate
checks, silently installs a trust root, opens firewall ports, or exposes the API.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, build_opener

from filelock import FileLock, Timeout

from .config import Config
from .utils import PROJECT_ROOT

_PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(item) for item in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))


def private_lan_ip(value: str) -> str:
    try:
        addr = ipaddress.IPv4Address(value)
    except (ValueError, TypeError) as exc:
        raise ValueError("Supply the server's confirmed private IPv4 address from ipconfig.") from exc
    if not any(addr in network for network in _PRIVATE_NETWORKS):
        raise ValueError("The LAN launcher accepts only an RFC 1918 private IPv4 address, not public, loopback or wildcard addresses.")
    return str(addr)


def checked_port(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ValueError("Port must be an integer from 1 to 65535.")
    return value


def https_origin(ip: str, port: int) -> str:
    addr = str(ipaddress.IPv4Address(ip))
    checked_port(port)
    return f"https://{addr}" + ("" if port == 443 else f":{port}")


@dataclass(frozen=True)
class LanSettings:
    ip: str
    https_port: int = 8443
    api_port: int = 8000

    def __post_init__(self):
        object.__setattr__(self, "ip", private_lan_ip(self.ip))
        checked_port(self.https_port)
        checked_port(self.api_port)
        if self.https_port == self.api_port:
            raise ValueError("The HTTPS and internal API ports must differ.")

    @property
    def origin(self) -> str:
        return https_origin(self.ip, self.https_port)


def per_install_state(root: Path) -> Path:
    """Keep the CA signing key out of the repository and shared output folders."""
    root = root.resolve()
    install_id = hashlib.sha256(str(root).encode()).hexdigest()[:16]
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "AmazonImageAutomation" / "lan" / install_id


def _quoted_path(path: Path) -> str:
    value = path.resolve().as_posix()
    if any(c in value for c in '"{}\r\n\t'):
        raise ValueError("Move the workspace to a path without quotes, braces or control characters.")
    return json.dumps(value, ensure_ascii=False)


def caddyfile(ip: str, https_port: int, api_port: int, dist: Path, storage: Path) -> str:
    """Generate a strict Caddyfile; loopback is supported only by the test helper."""
    ip = str(ipaddress.IPv4Address(ip))
    checked_port(https_port)
    checked_port(api_port)
    origin = https_origin(ip, https_port)
    local_origin = https_origin("127.0.0.1", https_port)
    site_addresses = origin if ip == "127.0.0.1" else f"{origin}, {local_origin}"
    binds = ip if ip == "127.0.0.1" else f"{ip} 127.0.0.1"
    # Explicitly replace forwarding headers. Never relay user-provided proxy identity.
    return f"""{{
    admin off
    auto_https disable_redirects
    skip_install_trust
    storage file_system {_quoted_path(storage)}
    servers {{
        protocols h1 h2
    }}
}}
{site_addresses} {{
    bind {binds}
    tls internal

    header {{
        X-Content-Type-Options nosniff
        X-Frame-Options DENY
        Referrer-Policy no-referrer
        Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
    }}

    @backend path /api /api/* /health
    handle @backend {{
        reverse_proxy 127.0.0.1:{api_port} {{
            header_up -Forwarded
            header_up X-Forwarded-For {{http.request.remote.host}}
            header_up X-Forwarded-Proto https
        }}
    }}

    handle {{
        root * {_quoted_path(dist)}
        header Cache-Control "no-cache"
        try_files {{path}} /index.html
        file_server
    }}
}}
"""


def _ensure_bindable(ip: str, port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind((ip, port))
        except OSError as exc:
            raise ValueError(
                f"Cannot bind {ip}:{port}. Confirm the IP is assigned to this computer and stop any process using the port."
            ) from exc


def _run(command: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    subprocess.run(command, cwd=cwd, env=env, check=True)


def _build_frontend(root: Path) -> Path:
    frontend = root / "frontend"
    npm = shutil.which("npm.cmd") if os.name == "nt" else shutil.which("npm")
    if not npm:
        raise FileNotFoundError("Node.js/npm was not found. Install the project's required Node.js version first.")
    lock_file = frontend / "package-lock.json"
    stamp = frontend / "node_modules" / ".lan-lock-sha256"
    digest = hashlib.sha256(lock_file.read_bytes()).hexdigest()
    cached = stamp.read_text(encoding="ascii").strip() if stamp.is_file() else ""
    if cached != digest or not (frontend / "node_modules" / ".bin" / ("vite.cmd" if os.name == "nt" else "vite")).is_file():
        print("Installing locked frontend dependencies...", flush=True)
        _run([npm, "ci"], frontend)
        stamp.write_text(digest, encoding="ascii")
    print("Building the production dashboard...", flush=True)
    _run([npm, "run", "build"], frontend, {**os.environ, "VITE_API_URL": "same-origin"})
    dist = frontend / "dist"
    if not (dist / "index.html").is_file():
        raise RuntimeError("Frontend build did not produce dist/index.html.")
    return dist


def _spawn(command: list[str], cwd: Path) -> subprocess.Popen:
    if os.name == "nt":
        return subprocess.Popen(command, cwd=cwd, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    return subprocess.Popen(command, cwd=cwd, start_new_session=True)


def _stop(process: subprocess.Popen | None, *, graceful_seconds: float = 20) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
        process.wait(timeout=graceful_seconds)
        return
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(certificate: Path | None = None):
    handlers = [ProxyHandler({}), _NoRedirect()]  # Never use an external HTTP proxy for host-local checks.
    if certificate:
        handlers.append(HTTPSHandler(context=ssl.create_default_context(cafile=str(certificate))))
    return build_opener(*handlers)


def _ensure_running(process: subprocess.Popen, component: str) -> None:
    if process.poll() is not None:
        raise RuntimeError(f"{component} exited unexpectedly (code {process.returncode}). See the process output above.")


def _wait_api(process: subprocess.Popen, port: int, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    opener = _opener()
    while time.monotonic() < deadline:
        _ensure_running(process, "API")
        try:
            with opener.open(f"http://127.0.0.1:{port}/health", timeout=1) as response:
                if json.load(response) == {"status": "ok"}:
                    return
        except (OSError, URLError, ValueError):
            pass
        time.sleep(0.25)
    raise RuntimeError("The loopback API did not become healthy. Check its console output.")


def _wait_tls(process: subprocess.Popen, origin: str, certificate: Path, timeout: float = 60) -> None:
    """Check the real HTTPS path using the dedicated CA, not an unverified TLS context."""
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        _ensure_running(process, "HTTPS gateway")
        try:
            if not certificate.is_file():
                raise FileNotFoundError("Waiting for the local CA certificate.")
            opener = _opener(certificate)
            with opener.open(origin + "/health", timeout=2) as response:
                if json.load(response) != {"status": "ok"}:
                    raise RuntimeError("Unexpected API health response.")
            with opener.open(origin + "/", timeout=2) as response:
                if "text/html" not in response.headers.get("Content-Type", ""):
                    raise RuntimeError("Dashboard did not return HTML.")
            # A correct forwarded HTTPS request reaches the auth boundary and gets 401,
            # never the insecure HTTP 403 or SPA's generic HTML fallback.
            try:
                with opener.open(origin + "/api/auth/me", timeout=2):
                    raise RuntimeError("Authentication endpoint unexpectedly allowed an anonymous request.")
            except HTTPError as exc:
                if exc.code != 401:
                    raise RuntimeError(f"Authentication readiness returned HTTP {exc.code}, expected 401.") from exc
            return
        except (OSError, URLError, ValueError, RuntimeError) as exc:
            last_error = str(exc)
            time.sleep(0.25)
    raise RuntimeError(f"The HTTPS gateway did not become healthy: {last_error}")


def _export_root(certificate: Path, public_path: Path) -> str:
    """Export only the public CA certificate, never any private key."""
    der = ssl.PEM_cert_to_DER_cert(certificate.read_text(encoding="ascii"))
    public_path.write_bytes(der)
    return hashlib.sha256(der).hexdigest().upper()


def _api_command(root: Path, cfg: Config, port: int) -> list[str]:
    command = [sys.executable, str(root / "run.py"), "api", "--host", "127.0.0.1", "--port", str(port)]
    if cfg.path is not None:
        command.extend(["--config", str(cfg.path.resolve())])
    return command


def serve_lan(cfg: Config, settings: LanSettings, *, caddy_executable: str | None = None,
              root: Path = PROJECT_ROOT) -> int:
    cfg.validate()
    caddy = shutil.which(caddy_executable or "caddy")
    if not caddy:
        raise FileNotFoundError("Caddy was not found. Install Caddy 2 on this host, add it to PATH, or supply --caddy <path>.")
    root = root.resolve()
    state = per_install_state(root)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        state.chmod(0o700)
    lock = FileLock(str(state / "serve.lock"), timeout=0)
    try:
        with lock:
            _ensure_bindable("127.0.0.1", settings.api_port)
            _ensure_bindable(settings.ip, settings.https_port)
            _ensure_bindable("127.0.0.1", settings.https_port)
            dist = _build_frontend(root)
            storage = state / "caddy-storage"
            storage.mkdir(exist_ok=True, mode=0o700)
            config = state / "Caddyfile"
            config.write_text(caddyfile(settings.ip, settings.https_port, settings.api_port, dist, storage), encoding="utf-8")
            _run([caddy, "validate", "--config", str(config), "--adapter", "caddyfile"], root)
            api = gateway = None
            try:
                api = _spawn(_api_command(root, cfg, settings.api_port), root)
                _wait_api(api, settings.api_port)
                gateway = _spawn([caddy, "run", "--config", str(config), "--adapter", "caddyfile"], root)
                ca = storage / "pki" / "authorities" / "local" / "root.crt"
                _wait_tls(gateway, settings.origin, ca)
                local_origin = https_origin("127.0.0.1", settings.https_port)
                _wait_tls(gateway, local_origin, ca)
                cert = state / "amazon-image-workspace-root.cer"
                fingerprint = _export_root(ca, cert)
                print("\nSecure LAN workspace is ready (server-side TLS and authentication checks passed).", flush=True)
                print(f"  Employee dashboard: {settings.origin}", flush=True)
                print(f"  Host administrator dashboard: {local_origin}", flush=True)
                print(f"  Public CA certificate: {cert}", flush=True)
                print(f"  Certificate SHA-256: {fingerprint}", flush=True)
                print("  Trust only this verified public certificate on participating computers. See README LAN setup.", flush=True)
                print("  API remains on loopback. Press Ctrl+C to stop both services.", flush=True)
                while True:
                    _ensure_running(api, "API")
                    _ensure_running(gateway, "HTTPS gateway")
                    time.sleep(0.5)
            finally:
                try:
                    _stop(gateway)
                finally:
                    _stop(api)
    except Timeout as exc:
        raise RuntimeError("A secure LAN launcher is already running for this repository.") from exc

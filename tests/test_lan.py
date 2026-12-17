"""Secure launcher unit tests plus an actual Caddy/HTTPS/API integration."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import ssl
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest
import uvicorn
from fastapi import Request

from src import lan
from src.api_server import create_app
from src.auth import AuthStore, auth_path
from src.config import Config

PASSWORD = "secure LAN integration password only"


@pytest.mark.parametrize("invalid", [
    "0.0.0.0", "127.0.0.1", "::1", "8.8.8.8", "100.64.0.1",
    "192.168.0.226\nmalicious", "192.168.0.226:8443", "https://192.168.0.226", "localhost",
])
def test_launcher_rejects_non_private_or_malformed_addresses(invalid):
    with pytest.raises(ValueError):
        lan.LanSettings(invalid)


@pytest.mark.parametrize("address", ["192.168.0.226", "10.2.3.4", "172.16.4.5"])
def test_verified_lan_address_and_ports(address):
    settings = lan.LanSettings(address)
    assert settings.origin == f"https://{address}:8443"
    assert lan.LanSettings(address, https_port=443).origin == f"https://{address}"
    with pytest.raises(ValueError):
        lan.LanSettings(address, https_port=8000)
    with pytest.raises(ValueError):
        lan.LanSettings(address, https_port=-1)


def test_caddy_config_keeps_api_private_and_browser_controls_local(tmp_path):
    dist = tmp_path/"project with spaces"/"dist"
    storage = tmp_path/"private data"
    config = lan.caddyfile("192.168.0.226",8443,8000,dist,storage)
    assert "https://192.168.0.226:8443, https://127.0.0.1:8443" in config
    assert "bind 192.168.0.226 127.0.0.1" in config
    assert "reverse_proxy 127.0.0.1:8000" in config
    assert "admin off" in config and "skip_install_trust" in config
    assert "auto_https disable_redirects" in config
    assert "header_up X-Forwarded-For {http.request.remote.host}" in config
    assert "header_up X-Forwarded-Proto https" in config
    assert "header_up -Forwarded" in config
    assert f'root * "{dist.resolve().as_posix()}"' in config
    assert f'storage file_system "{storage.resolve().as_posix()}"' in config
    assert "try_files {path} /index.html" in config
    assert "tls internal" in config and "0.0.0.0" not in config
    assert "protocols h1 h2" in config
    assert "connect-src 'self'" in config
    with pytest.raises(ValueError,match="braces"):
        lan.caddyfile("192.168.0.226",8443,8000, tmp_path/"bad{path",storage)


def test_app_data_is_not_inside_repo_and_private_state_is_install_specific(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path/"localappdata"))
    monkeypatch.setenv("XDG_DATA_HOME",str(tmp_path/"localappdata"))
    a = lan.per_install_state(tmp_path/"repo")
    b = lan.per_install_state(tmp_path/"another")
    assert a.parent == b.parent and a != b
    assert not a.is_relative_to(tmp_path/"repo")


def test_internal_api_command_overrides_any_configured_public_bind(tmp_path):
    path = tmp_path/"config with spaces.yaml"
    cfg = Config({"api":{"host":"0.0.0.0"}}, path)
    command = lan._api_command(tmp_path,cfg,9000)
    assert command[2:7] == ["api","--host","127.0.0.1","--port","9000"]
    assert command[-2:] == ["--config",str(path.resolve())]


def test_port_conflict_detected_before_start():
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1",0))
        occupied.listen()
        with pytest.raises(ValueError,match="Cannot bind"):
            lan._ensure_bindable("127.0.0.1",occupied.getsockname()[1])


def test_gateway_failure_always_stops_started_backend(tmp_path, pipeline_config, monkeypatch):
    state = tmp_path/"state"
    dist = tmp_path/"dist"
    dist.mkdir()
    (dist/"index.html").write_text("<html>Dashboard</html>")
    api = object()
    stopped = []
    monkeypatch.setattr(lan.shutil, "which", lambda _name:"caddy-test")
    monkeypatch.setattr(lan, "per_install_state", lambda _root:state)
    monkeypatch.setattr(lan, "_ensure_bindable", lambda *_:None)
    monkeypatch.setattr(lan, "_build_frontend", lambda _:dist)
    monkeypatch.setattr(lan, "_run", lambda *_:None)
    monkeypatch.setattr(lan, "_wait_api", lambda *_:None)
    monkeypatch.setattr(lan, "_stop", lambda process:stopped.append(process))
    def spawn(command, _root):
        if command[0] == "caddy-test":
            raise RuntimeError("gateway startup failed")
        return api
    monkeypatch.setattr(lan, "_spawn", spawn)
    with pytest.raises(RuntimeError,match="gateway startup failed"):
        lan.serve_lan(pipeline_config,lan.LanSettings("192.168.0.226"),root=tmp_path)
    assert stopped == [None,api]


def test_supervisor_stops_gateway_then_api_on_exit(tmp_path,pipeline_config,monkeypatch):
    dist=tmp_path/"dist"
    dist.mkdir()
    (dist/"index.html").write_text("<html>Dashboard</html>")
    api,gateway=object(),object()
    stopped=[]
    monkeypatch.setattr(lan.shutil,"which",lambda _: "caddy-test")
    monkeypatch.setattr(lan,"per_install_state",lambda _:tmp_path/"state")
    monkeypatch.setattr(lan,"_ensure_bindable",lambda *_:None)
    monkeypatch.setattr(lan,"_build_frontend",lambda _:dist)
    monkeypatch.setattr(lan,"_run",lambda *_:None)
    monkeypatch.setattr(lan,"_spawn",lambda command,_:gateway if command[0]=="caddy-test" else api)
    monkeypatch.setattr(lan,"_wait_api",lambda *_:None)
    monkeypatch.setattr(lan,"_wait_tls",lambda *_:None)
    monkeypatch.setattr(lan,"_export_root",lambda *_:"test fingerprint")
    monkeypatch.setattr(lan,"_stop",lambda process:stopped.append(process))
    def fail(*_):
        raise RuntimeError("child exited")
    monkeypatch.setattr(lan,"_ensure_running",fail)
    with pytest.raises(RuntimeError,match="child exited"):
        lan.serve_lan(pipeline_config,lan.LanSettings("10.1.1.1"),root=tmp_path)
    assert stopped==[gateway,api]


def test_missing_caddy_reports_prerequisite(tmp_path,pipeline_config,monkeypatch):
    monkeypatch.setattr(lan.shutil,"which",lambda _:None)
    with pytest.raises(FileNotFoundError,match="Caddy was not found"):
        lan.serve_lan(pipeline_config,lan.LanSettings("192.168.0.226"),root=tmp_path)


def _local_private_ip():
    try:
        entries = socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET)
    except OSError:
        return None
    for entry in entries:
        ip=entry[4][0]
        try:
            lan.private_lan_ip(ip)
        except ValueError:
            continue
        return ip
    return None


def test_real_caddy_reverse_proxy_with_tls_and_session_controls(tmp_path,pipeline_config):
    caddy=shutil.which("caddy")
    if not caddy:
        if os.environ.get("AMZ_REQUIRE_CADDY")=="1":
            pytest.fail("CI requires an installed Caddy binary for the secure-LAN integration test")
        pytest.skip("Caddy not installed; real HTTPS gateway integration requires Caddy 2")
    pipeline_config.data["api"]={"jobs_db":str(tmp_path/"jobs.sqlite3")}
    auth=AuthStore(auth_path(pipeline_config,tmp_path))
    auth.create_user("admin","Integration Admin",PASSWORD,"admin",bootstrap=True)
    app=create_app(config_loader=lambda:pipeline_config,project_root=tmp_path,start_worker=False)
    @app.get("/api/test-proxy")
    def echo(request:Request):
        return {"scheme":request.url.scheme,"client":request.client.host}
    listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    listener.bind(("127.0.0.1",0))
    api_port=listener.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,log_level="error",proxy_headers=True,forwarded_allow_ips="127.0.0.1"))
    thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True)
    thread.start()
    gateway=None
    try:
        import time
        deadline=time.monotonic()+20
        while not server.started and thread.is_alive() and time.monotonic()<deadline:
            time.sleep(.05)
        assert server.started
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1",0))
            https_port=probe.getsockname()[1]
        ip=_local_private_ip() or "127.0.0.1"
        if ip!="127.0.0.1":
            lan._ensure_bindable(ip,https_port)
        origins={lan.https_origin(ip,https_port),lan.https_origin("127.0.0.1",https_port)}
        dist=tmp_path/"dist"
        dist.mkdir()
        (dist/"index.html").write_text("<html>Workspace</html>",encoding="utf-8")
        storage=tmp_path/"private"
        storage.mkdir()
        config=tmp_path/"Caddyfile"
        config.write_text(lan.caddyfile(ip,https_port,api_port,dist,storage),encoding="utf-8")
        lan._run([caddy,"validate","--config",str(config),"--adapter","caddyfile"],tmp_path)
        gateway=lan._spawn([caddy,"run","--config",str(config),"--adapter","caddyfile"],tmp_path)
        ca=storage/"pki"/"authorities"/"local"/"root.crt"
        for origin in origins:
            lan._wait_tls(gateway,origin,ca,timeout=45)
        certificate=tmp_path/"employee-root.cer"
        fingerprint=lan._export_root(ca,certificate)
        assert fingerprint==hashlib.sha256(certificate.read_bytes()).hexdigest().upper()
        assert certificate.read_bytes()==ssl.PEM_cert_to_DER_cert(ca.read_text())
        from urllib.request import Request as HttpRequest
        for origin in origins:
            opener=lan._opener(ca)
            with opener.open(origin+"/users",timeout=5) as response:
                assert response.read()==b"<html>Workspace</html>"
                assert "connect-src 'self'" in response.headers["Content-Security-Policy"]
            req=HttpRequest(origin+"/api/test-proxy",headers={"X-Forwarded-For":"8.8.8.8","X-Forwarded-Proto":"http","Forwarded":"for=8.8.8.8;proto=http"})
            with opener.open(req,timeout=5) as response:
                observed=json.load(response)
            assert observed["scheme"]=="https"
            assert observed["client"]==urlsplit(origin).hostname
            with opener.open(HttpRequest(origin+"/api/auth/login",data=json.dumps({"username":"admin","password":PASSWORD}).encode(),
                                         headers={"Content-Type":"application/json","Origin":origin}),timeout=5) as response:
                data=json.load(response)["data"]
            assert data["user"]["role"]=="admin"
            with opener.open(HttpRequest(origin+"/api/auth/me",headers={"Authorization":"Bearer "+data["token"]}),timeout=5) as response:
                assert json.load(response)["data"]["username"]=="admin"
            with pytest.raises(HTTPError) as err:
                opener.open(origin+"/api/auth/me",timeout=5)
            assert err.value.code==401
    finally:
        lan._stop(gateway,graceful_seconds=10)
        server.should_exit=True
        thread.join(timeout=10)
        listener.close()

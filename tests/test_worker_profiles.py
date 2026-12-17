from pathlib import Path
from types import SimpleNamespace

import pytest

from src.config import ConfigError
from src.worker_profiles import worker_config, assert_worker_browser

USER1 = "a" * 32
USER2 = "b" * 32


def setup(cfg, tmp_path):
    cfg.data["api"] = {"worker_mode": "dedicated", "max_workers": 3,
                       "max_parallel_tabs": 8, "worker_profile_root": str(tmp_path / "profiles"),
                       "worker_profiles": {USER1: 9301, USER2: 9302}}
    cfg.validate()
    return cfg


def test_profiles_and_tab_budget_isolate_configuration(pipeline_config, tmp_path):
    cfg = setup(pipeline_config, tmp_path)
    cfg.set_out_folder("seller-a")
    first, second = worker_config(cfg, USER1), worker_config(cfg, USER2)
    assert first.get("gemini.cdp_url") == "http://127.0.0.1:9301"
    assert second.get("gemini.cdp_url") == "http://127.0.0.1:9302"
    assert Path(first.get("gemini.user_data_dir")).name == USER1
    assert Path(second.get("gemini.user_data_dir")).name == USER2
    assert first.out_folder == second.out_folder == "seller-a"
    assert first.get("gemini.parallel_tabs") == first.get("chatgpt.parallel_tabs") == 2
    assert cfg.get("gemini.cdp_url") is None
    first.validate()
    with pytest.raises(ValueError, match="No dedicated"):
        worker_config(cfg, "c" * 32)


def test_duplicate_port_and_public_output_profile_rejected(pipeline_config, tmp_path):
    cfg = setup(pipeline_config, tmp_path)
    cfg.data["api"]["worker_profiles"][USER2] = 9301
    with pytest.raises(ConfigError, match="unique"):
        cfg.validate()
    cfg.data["api"]["worker_profiles"][USER2] = 9302
    cfg.data["api"]["worker_profile_root"] = str(cfg.out_root() / "profiles")
    with pytest.raises(ConfigError, match="separate"):
        cfg.validate()


def test_worker_browser_refuses_other_process_or_profile(pipeline_config, tmp_path, monkeypatch):
    import psutil
    cfg = worker_config(setup(pipeline_config, tmp_path), USER1)
    listener = SimpleNamespace(pid=1, status=psutil.CONN_LISTEN,
                               laddr=SimpleNamespace(port=9301, ip="127.0.0.1"))
    monkeypatch.setattr(psutil, "net_connections", lambda **kw: [listener])
    args = [f"--user-data-dir={cfg.get('gemini.user_data_dir')}", "--remote-debugging-port=9301"]
    proc = SimpleNamespace(name=lambda: "chrome.exe", cmdline=lambda: args)
    monkeypatch.setattr(psutil, "Process", lambda pid: proc)
    assert_worker_browser(cfg)
    args[0] = f"--user-data-dir={tmp_path / 'other'}"
    with pytest.raises(RuntimeError, match="another process"):
        assert_worker_browser(cfg)
    listener.laddr.ip = "0.0.0.0"
    with pytest.raises(RuntimeError, match="another process"):
        assert_worker_browser(cfg)


def test_dedicated_admin_controls_and_scoped_generation(pipeline_config, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from src.api_server import create_app
    from src.auth import AuthStore, auth_path
    from test_sellers import token, data, create_seller, PASSWORD, TEMP, ASIN

    cfg = pipeline_config
    auth = AuthStore(auth_path(cfg, tmp_path))
    admin = auth.create_user("admin", "Admin", PASSWORD, "admin", bootstrap=True)
    alice = auth.create_user("alice", "Alice", TEMP, "employee", actor=admin["id"])
    bob = auth.create_user("bob", "Bob", TEMP, "employee", actor=admin["id"])
    for user in (alice, bob):
        auth.change_password(user["id"], TEMP, PASSWORD)
    cfg.data["api"] = {"worker_mode": "dedicated", "max_workers": 2,
                       "worker_profile_root": str(tmp_path / "profiles"),
                       "worker_profiles": {alice["id"]: 9301}}
    calls = []
    monkeypatch.setattr("src.api_server.open_normal_login",
                        lambda bound: calls.append(bound.get("gemini.cdp_url")))
    app = create_app(config_loader=lambda: cfg, project_root=tmp_path, start_worker=False)
    with TestClient(app, base_url="https://testserver") as client:
        ah, uh, bh = token(client,"admin"), token(client,"alice"), token(client,"bob")
        data(create_seller(client, ah, "A", "seller-a", [alice["id"]]), 201)
        data(create_seller(client, ah, "B", "seller-b", [bob["id"]]), 201)
        workers = data(client.get("/api/workers", headers=ah))
        assert workers["mode"] == "dedicated" and workers["maxWorkers"] == 2
        assert client.get("/api/workers", headers=uh).status_code == 403
        endpoint = f"/api/workers/{alice['id']}/connect"
        assert client.post(endpoint, headers=uh, json={}).status_code == 403
        assert client.post("/api/gemini/connect", headers=ah, json={}).status_code == 409
        assert client.post(endpoint, headers=ah, json={}).status_code == 200
        assert calls == ["http://127.0.0.1:9301"]
        options = data(client.get("/api/workspace/options?out=seller-a", headers=uh))
        assert options["workerAssigned"] and "worker_profiles" not in options
        assert not data(client.get("/api/workspace/options?out=seller-b", headers=bh))["workerAssigned"]
        assert client.post("/api/generate", headers=bh, json={"out":"seller-b","asins":[ASIN]}).status_code == 409
        assert client.post("/api/generate", headers=uh, json={"out":"seller-b","asins":[ASIN]}).status_code == 403
        job = data(client.post("/api/generate", headers=uh, json={"out":"seller-a","asins":[ASIN]}), 202)
        row = app.state.jobs.store.get(job["jobId"])
        assert row["ownerId"] == alice["id"]
        assert "cdp_url" not in row["payload"]
        assert client.post(endpoint, headers=ah, json={}).status_code == 409

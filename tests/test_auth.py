"""Actual API/session authorization, revocation, bootstrap and storage regressions."""
import hashlib
import sqlite3
import time

from fastapi.testclient import TestClient
import pytest

from src.api_server import create_app
from src.auth import AuthStore, AuthError, SESSION_IDLE, auth_path
from src.config import Config

PASSWORD = "administrator password for offline tests"
TEMP = "employee temporary password for offline tests"
NEW = "employee changed password for offline tests"


@pytest.fixture
def auth_app(tmp_path, pipeline_config):
    store = AuthStore(auth_path(pipeline_config, tmp_path))
    administrator = store.create_user("admin", "Administrator", PASSWORD, "admin", bootstrap=True)
    app = create_app(config_loader=lambda: pipeline_config, project_root=tmp_path, start_worker=False)
    with TestClient(app, base_url="https://testserver") as client:
        result = client.post("/api/auth/login", json={"username": "ADMIN", "password": PASSWORD})
        assert result.status_code == 200
        yield client, store, administrator, header(result.json()["data"]["token"])


def header(token):
    return {"Authorization": "Bearer " + token}


def create_employee(client, admin, role="employee"):
    result = client.post("/api/users", json={"username": "operator", "name": "Operator",
                              "password": TEMP, "role": role}, headers=admin)
    assert result.status_code == 201, result.text
    return result.json()["data"]


def login(client, password=TEMP, username="operator"):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return header(response.json()["data"]["token"])


def test_unassigned_employee_is_denied_operational_data_and_job_owner_is_server_derived(auth_app):
    client, _, admin_user, admin = auth_app
    employee = create_employee(client, admin)
    assert employee["mustChangePassword"]
    session = login(client)
    assert client.get("/api/auth/me", headers=session).json()["data"]["id"] == employee["id"]
    assert client.get("/api/jobs", headers=session).status_code == 403
    assert client.get("/api/outputs", headers=session).status_code == 403
    assert client.post("/api/auth/password", headers=session,
                       json={"currentPassword": TEMP, "password": NEW}).status_code == 200
    assert client.get("/api/auth/me", headers=session).status_code == 401
    session = login(client, NEW)
    assert client.get("/api/outputs", headers=session).json()["data"]["details"] == []
    assert client.get("/api/sellers", headers=session).json()["data"] == []
    get_routes = ["/api/asins", "/api/asins/B012345678", "/api/asins/B012345678/plan",
                  "/api/asins/B012345678/slots", "/api/asins/B012345678/slots/01_hero_white/image",
                  "/api/jobs", "/api/settings", "/api/stats", "/api/workspace/options",
                  "/api/watermark/jobs", "/api/gemini/connection", "/api/health", "/api/users", "/api/users/audit",
                  "/api/sellers/audit"]
    for route in get_routes:
        assert client.get(route, headers=session).status_code == 403, route
    assert client.get("/api/jobs/job-abcd", headers=session).status_code == 404
    for route, body in [
        ("/api/asins", {"asins": ["B012345678"]}),
        ("/api/generate", {"asins": ["B012345678"]}),
        ("/api/download", {"asins": ["B012345678"]}),
        ("/api/watermark/clean", {"asins": ["B012345678"]}),
        ("/api/asins/B012345678/review", {"approved": True}),
    ]:
        assert client.post(route, headers=session, json=body).status_code == 403, route
    post_routes = ["/api/outputs", "/api/settings", "/api/sellers", "/api/sellers/abc/update",
                   "/api/gemini/connect", "/api/gemini/start", "/api/gemini/verify", "/api/users",
                   f"/api/users/{admin_user['id']}/update", f"/api/users/{admin_user['id']}/reset-password"]
    for route in post_routes:
        assert client.post(route, headers=session, json={}).status_code == 403, route
    response = client.post("/api/generate", headers=admin,
                           json={"asins": ["B012345678"], "user_id": employee["id"]})
    assert response.status_code == 422
    job = client.post("/api/generate", headers=admin, json={"asins": ["B012345678"]}).json()["data"]["jobId"]
    record = client.get(f"/api/jobs/{job}", headers=admin).json()["data"]
    assert record["ownerId"] == admin_user["id"]


def test_admin_controls_revoke_sessions_and_prevent_self_lockout(auth_app):
    client, store, admin_user, admin = auth_app
    employee = create_employee(client, admin)
    session = login(client)
    duplicate = client.post("/api/users", headers=admin,
                            json={"username":"OPERATOR", "name":"Duplicate", "password": TEMP, "role":"employee"})
    assert duplicate.status_code == 409
    path = f"/api/users/{employee['id']}"
    assert client.post(path+"/update", headers=admin,
                       json={"name":"Operator", "role":"employee", "active":False}).status_code == 200
    assert client.get("/api/auth/me", headers=session).status_code == 401
    assert client.post("/api/auth/login", json={"username":"operator","password":TEMP}).status_code == 401
    assert client.post(path+"/update", headers=admin,
                       json={"name":"Operator", "role":"employee", "active":True}).status_code == 200
    session = login(client)
    assert client.post(path+"/reset-password", headers=admin, json={"password":NEW}).status_code == 200
    assert client.get("/api/auth/me", headers=session).status_code == 401
    session = login(client, NEW)
    assert client.get("/api/auth/me", headers=session).json()["data"]["mustChangePassword"]
    assert client.post(f"/api/users/{admin_user['id']}/update", headers=admin,
                       json={"name":"Admin","role":"employee","active":True}).status_code == 409
    assert client.post(f"/api/users/{admin_user['id']}/reset-password", headers=admin,
                       json={"password":NEW}).status_code == 409
    audit = client.get("/api/users/audit", headers=admin).json()["data"]
    assert {"user_created","user_updated","password_reset"} <= {row["action"] for row in audit}
    assert TEMP.encode() not in store.path.read_bytes()
    assert NEW.encode() not in store.path.read_bytes()


def test_sessions_expire_and_logout_revokes_only_the_current_token(auth_app):
    client, store, _, admin = auth_app
    other = login(client, PASSWORD, "admin")
    token = other["Authorization"].split()[1]
    with sqlite3.connect(store.path) as db:
        row = db.execute("SELECT token_hash FROM sessions WHERE token_hash=?",
                         (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        assert row and token not in row
        db.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?",
                   (int(time.time()) - SESSION_IDLE - 1, row[0]))
    assert client.get("/api/auth/me", headers=other).status_code == 401
    assert client.get("/api/auth/me", headers=admin).status_code == 200
    assert client.post("/api/auth/logout", headers=admin, json={}).status_code == 200
    assert client.get("/api/auth/me", headers=admin).status_code == 401


def test_bootstrap_and_transport_are_fail_closed(tmp_path, pipeline_config):
    app = create_app(config_loader=lambda:pipeline_config, project_root=tmp_path,start_worker=False)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.post("/api/users", json={"username":"admin","name":"Admin","role":"admin","password":PASSWORD}).status_code == 401
        assert client.post("/api/auth/login", json={"username":"admin","password":PASSWORD}).status_code == 401
    store = AuthStore(auth_path(pipeline_config,tmp_path))
    store.create_user("admin","Admin",PASSWORD,"admin",bootstrap=True)
    with pytest.raises(AuthError, match="already exists"):
        store.create_user("second","Second",PASSWORD,"admin",bootstrap=True)
    with TestClient(app, base_url="http://testserver", client=("192.168.1.88",50000)) as client:
        assert client.post("/api/auth/login", json={"username":"admin","password":PASSWORD}).status_code == 403
    with TestClient(app, base_url="https://testserver", client=("192.168.1.88",50000)) as client:
        assert client.post("/api/auth/login", headers={"Origin":"http://192.168.1.88:5173"},
                           json={"username":"admin","password":PASSWORD}).status_code == 403
    with TestClient(app, base_url="http://localhost", client=("127.0.0.1",50000)) as client:
        assert client.post("/api/auth/login", json={"username":"admin","password":PASSWORD}).status_code == 200


def test_attempt_limits_persist_and_admin_recovery_revokes_sessions(tmp_path):
    path = tmp_path/"auth.sqlite3"
    store = AuthStore(path)
    store.create_user("admin","Admin",PASSWORD,"admin",bootstrap=True)
    session = store.login("admin", PASSWORD, "127.0.0.1")["token"]
    for _ in range(8):
        with pytest.raises(AuthError) as err:
            store.login("admin","incorrect", "127.0.0.1")
        assert err.value.status == 401
    with pytest.raises(AuthError) as err:
        AuthStore(path).login("admin",PASSWORD,"127.0.0.1")
    assert err.value.status == 429
    store.recover_admin("admin",NEW)
    with pytest.raises(AuthError):
        store.session(session)
    assert store.login("admin",NEW,"127.0.0.1")["user"]["role"] == "admin"


def test_amazon_credentials_are_write_only_and_empty_updates_preserve_them():
    # Verify serialization using a temporary standalone configuration.
    from src.api_settings import public_settings, persist_settings, SettingsUpdate
    from pathlib import Path
    import tempfile
    import yaml
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        path = root/"config.yaml"
        raw = {"amazon":{"domain":"amazon.in"}, "output":{"root":str(root/"output")}, "paapi":{"access_key":"key","secret_key":"private-secret"},
               "spapi":{"client_id":"client","client_secret":"private-client-secret","refresh_token":"private-refresh"}}
        path.write_text(yaml.safe_dump(raw),encoding="utf-8")
        config = Config(raw,path)
        public = public_settings(config)
        assert public["paapi"]["secretKey"] == "" and public["spapi"]["refreshToken"] == ""
        saved = persist_settings(config, SettingsUpdate.model_validate({"paapi":{"secretKey":""},
                                                "spapi":{"refreshToken":""}}), root)
        assert saved.get("paapi.secret_key") == "private-secret"
        assert saved.get("spapi.refresh_token") == "private-refresh"

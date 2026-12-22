"""Exercise seller authorization over actual API requests, disk files and SQLite jobs."""
from __future__ import annotations

import copy
import hashlib
import io
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.api_server import create_app
from src.auth import AuthStore, auth_path
from src.config import Config
from src.models import ProductData
from src.pipeline import compute_input_digest, compute_source_digest
from src.prompt_gallery import SLOT_IDS
from src.prompts import build_bundle
from src.tracker import build_tracker, tracking_csv_path
from src.utils import image_fingerprint, read_json, write_json

ASIN = "B012345678"
SLOT = SLOT_IDS[0]
PASSWORD = "offline seller fixture password"
TEMP = "offline temporary seller password"


def token(client, username, password=PASSWORD):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["data"]["token"]}


def data(response, status=200):
    assert response.status_code == status, response.text
    return response.json()["data"]


@pytest.fixture
def setup_sellers(tmp_path, pipeline_config):
    settings = pipeline_config
    settings.data["sheet"] = {"enabled": True, "backend": "csv", "csv_path": str(tmp_path / "global.csv")}
    auth = AuthStore(auth_path(settings, tmp_path))
    admin = auth.create_user("admin", "Admin", PASSWORD, "admin", bootstrap=True)
    employees = {}
    for username in ("alice", "bob", "teammate"):
        employees[username] = auth.create_user(username, username.title(), TEMP, "employee", actor=admin["id"])
        auth.change_password(employees[username]["id"], TEMP, PASSWORD)
    app = create_app(config_loader=lambda: settings, project_root=tmp_path, start_worker=False)
    with TestClient(app, base_url="https://testserver") as client:
        headers = {name: token(client, name) for name in ("admin", *employees)}
        yield client, app, settings, admin, employees, headers


def create_seller(client, headers, name, folder, employees, adopt=False):
    return client.post("/api/sellers", headers=headers, json={
        "name": name, "folder": folder, "employeeIds": employees, "adoptExisting": adopt,
    })


def update(client, headers, seller, employee_ids=None, active=True):
    return client.post(f"/api/sellers/{seller['id']}/update", headers=headers, json={
        "name": seller["name"], "active": active,
        "employeeIds": seller.get("employeeIds", []) if employee_ids is None else employee_ids,
    })


def scoped(base: Config, folder: str) -> Config:
    return Config(copy.deepcopy(base.data), base.path).set_out_folder(folder)


def bundle(cfg, title, color):
    directory = cfg.asin_dir(ASIN)
    bases, generated = directory / "base_images", directory / "generated"
    bases.mkdir(parents=True, exist_ok=True)
    generated.mkdir(exist_ok=True)
    ref = bases / "01.png"
    Image.new("RGB", (600, 800), color).save(ref)
    refs = [image_fingerprint(ref)]
    product = ProductData(asin=ASIN, title=title, brand=title, scrape_status="ok")
    prompts, _ = build_bundle(product, directory, cfg)
    path = generated / f"{SLOT}.png"
    Image.new("RGB", (750, 1000), color).save(path)
    record = {"status":"ok", "file": f"generated/{SLOT}.png", "at":"2024-01-01T00:00:00+00:00",
              "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "image_fingerprint":image_fingerprint(path),
              "input_digest":compute_input_digest(cfg,prompts[0],refs),
              "generation_digest":compute_input_digest(cfg,prompts[0],refs,include_watermark=False)}
    write_json(directory / "product.json", product.to_dict())
    write_json(directory / "manifest.json", {"asin":ASIN,"source_digest":compute_source_digest(product,refs),
               "product": product.to_dict(), "slots":{SLOT:record}, "stages":{"generate":{"status":"ok"}}})
    return path


def register_pair(client, employees, headers):
    a = data(create_seller(client, headers["admin"], "Seller A", "seller-a",
                           [employees["alice"]["id"], employees["teammate"]["id"]]), 201)
    b = data(create_seller(client, headers["admin"], "Seller B", "seller-b",
                           [employees["bob"]["id"]]), 201)
    return a, b


def test_same_asin_is_isolated_across_all_routes_and_binary_downloads(setup_sellers):
    client, app, cfg, admin, employees, h = setup_sellers
    a, b = register_pair(client, employees, h)
    path_a = bundle(scoped(cfg,"seller-a"), "Alice product", "red")
    path_b = bundle(scoped(cfg,"seller-b"), "Bob product", "blue")
    bundle(cfg, "Legacy root secret", "green")
    own = data(client.get("/api/sellers", headers=h["alice"]))
    assert [s["id"] for s in own] == [a["id"]] and "employeeIds" not in own[0]
    outputs = data(client.get("/api/outputs", headers=h["alice"]))
    assert outputs["folders"] == ["seller-a"] and outputs["defaultProducts"] == 0
    assert outputs["details"][0]["label"] == "Seller A"
    root = f"/api/asins/{ASIN}"
    routes = ["/api/asins", root, root+"/plan", root+"/slots", root+f"/slots/{SLOT}/image",
              "/api/stats", "/api/watermark/jobs", "/api/workspace/options", "/api/jobs"]
    for route in routes:
        for folder in ("seller-b", "", "unregistered"):
            response = client.get(route, params={"out":folder}, headers=h["alice"])
            assert response.status_code == 403, (route, folder, response.text)
    for route, body in [("/api/asins", {"asins":[ASIN]}), ("/api/generate",{"asins":[ASIN]}),
                        ("/api/watermark/clean",{"asins":[ASIN]}), ("/api/download",{"asins":[ASIN]})]:
        for folder in ("seller-b", "", "unregistered"):
            assert client.post(route, headers=h["alice"], json={**body,"out":folder}).status_code == 403
    assert client.post(root+"/review?out=seller-b", headers=h["alice"], json={"approved":True}).status_code == 403
    assert data(client.get(root+"?out=seller-a",headers=h["alice"]))["title"] == "Alice product"
    assert data(client.get(root+"?out=seller-b",headers=h["bob"]))["title"] == "Bob product"
    rows = data(client.get("/api/asins?out=SELLER-A",headers=h["alice"]))
    assert [row["title"] for row in rows] == ["Alice product"]
    assert len(data(client.get(root+"/plan?out=seller-a",headers=h["alice"]))["panels"]) == 8
    slots = data(client.get(root+"/slots?out=seller-a",headers=h["alice"]))
    assert slots[0]["status"] == "completed", slots[0]
    assert slots[0]["imageUrl"].endswith("?out=seller-a")
    assert client.get(slots[0]["imageUrl"],headers=h["alice"]).content == path_a.read_bytes()
    assert client.get(slots[0]["imageUrl"],headers=h["bob"]).status_code == 403
    assert data(client.get("/api/stats?out=seller-a",headers=h["alice"]))["totalImagesGenerated"] == 1
    assert data(client.post(root+"/review?out=seller-a",headers=h["alice"],
                            json={"approved":True,"slot_ids":[SLOT]}))[0]["reviewStatus"] == "approved"
    assert read_json(path_a.parent.parent/"manifest.json",{})["slots"][SLOT]["review"]["reviewer_id"] == employees["alice"]["id"]
    assert "review" not in read_json(path_b.parent.parent/"manifest.json",{})["slots"][SLOT]
    download = client.post("/api/download",headers=h["alice"],json={"asins":[ASIN],"out":"seller-a","approvedOnly":True})
    assert download.status_code == 200
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert archive.namelist() == [f"{ASIN}/{SLOT}.png"]
        assert archive.read(archive.namelist()[0]) == path_a.read_bytes() != path_b.read_bytes()
    for route in ("/api/users", "/api/settings", "/api/health", "/api/gemini/connection", "/api/sellers/audit"):
        assert client.get(route, headers=h["alice"]).status_code == 403


def test_jobs_follow_seller_scope_and_assignment_revocation(setup_sellers):
    client, app, cfg, admin, employees, h = setup_sellers
    a, b = register_pair(client, employees, h)
    store = app.state.jobs.store
    def enqueue(user, folder):
        return data(client.post("/api/asins", headers=h[user],json={"asins":[ASIN],"out":folder}),202)["jobId"]
    aid = enqueue("alice","seller-a")
    bid = enqueue("bob","seller-b")
    enqueue("bob","seller-b")
    legacy = store.create("scrape", {"asins":[ASIN], "out":"seller-a", "user_id":admin["id"]})
    store.mutate(legacy["id"],lambda row: row.update(status="cancelled"))
    records = data(client.get("/api/jobs?out=seller-a&limit=1",headers=h["alice"]))
    assert [row["id"] for row in records] == [aid]
    assert records[0]["sellerId"] == a["id"] and records[0]["ownerId"] == employees["alice"]["id"]
    assert data(client.get(f"/api/jobs/{aid}",headers=h["teammate"]))["canControl"] is False
    for jobid in (bid, legacy["id"]):
        assert client.get(f"/api/jobs/{jobid}",headers=h["alice"]).status_code == 404
        assert client.post("/api/jobs/control",headers=h["alice"],json={"jobId":jobid,"action":"cancel"}).status_code == 404
    assert client.post("/api/jobs/control",headers=h["teammate"],json={"jobId":aid,"action":"cancel"}).status_code == 403
    assert client.post("/api/asins",headers=h["alice"],
                       json={"asins":[ASIN],"out":"seller-a","seller_id":b["id"],"user_id":employees["bob"]["id"]}).status_code == 422
    # Scrape -> generation inherits the exact seller identity and owner.
    parent = store.finish(aid, lambda row: row.update(status="completed"), {"asins":[ASIN]})
    child = store.get(parent["childJobId"])
    assert child["payload"]["seller_id"] == a["id"]
    assert child["ownerId"] == employees["alice"]["id"]
    assert data(client.get(f"/api/jobs/{child['id']}",headers=h["alice"]))["sellerId"] == a["id"]
    assert client.get(f"/api/jobs/{child['id']}",headers=h["bob"]).status_code == 404
    # Archiving cannot strand active jobs. Revocation itself is immediate.
    assert update(client,h["admin"],a,active=False).status_code == 409
    data(update(client,h["admin"],a,[employees["teammate"]["id"]]))
    assert data(client.get("/api/sellers",headers=h["alice"])) == []
    assert client.get("/api/asins?out=seller-a",headers=h["alice"]).status_code == 403
    assert client.get(f"/api/jobs/{child['id']}",headers=h["alice"]).status_code == 404
    assert client.post("/api/jobs/control",headers=h["alice"],json={"jobId":child["id"],"action":"cancel"}).status_code == 404
    assert data(client.post("/api/jobs/control",headers=h["admin"],json={"jobId":child["id"],"action":"cancel"}))["status"] == "cancelled"
    retry = data(client.post("/api/jobs/control",headers=h["admin"],json={"jobId":child["id"],"action":"retry"}))
    assert retry["sellerId"] == a["id"] and retry["ownerId"] == admin["id"]
    assert store.get(retry["id"])["payload"]["out"] == "seller-a"
    data(client.post("/api/jobs/control",headers=h["admin"],json={"jobId":retry["id"],"action":"cancel"}))
    data(update(client,h["admin"],a,[employees["teammate"]["id"]],active=False))
    assert client.get("/api/asins?out=seller-a",headers=h["teammate"]).status_code == 403
    assert client.get("/api/asins?out=seller-a",headers=h["admin"]).status_code == 200
    assert client.post("/api/asins",headers=h["admin"],json={"asins":[ASIN],"out":"seller-a"}).status_code == 409
    # Existing data and same assignments persist through a fresh DB object.
    from src.sellers import SellerStore
    assert SellerStore(AuthStore(app.state.auth.path)).list(employees["teammate"]["id"]) == []
    assert {"seller_created","seller_updated"} <= {event["action"] for event in data(client.get("/api/sellers/audit",headers=h["admin"]))}


def test_registry_adoption_validation_storage_binding_and_account_changes(setup_sellers):
    client, app, cfg, admin, employees, h = setup_sellers
    legacy = scoped(cfg,"existing-batch")
    path = bundle(legacy,"Existing legacy product","purple")
    alice = employees["alice"]["id"]
    assert client.get("/api/asins?out=existing-batch",headers=h["alice"]).status_code == 403
    assert create_seller(client,h["admin"],"Existing","existing-batch",[alice]).status_code == 409
    assert create_seller(client,h["admin"],"Missing","does-not-exist",[alice],True).status_code == 404
    seller = data(create_seller(client,h["admin"],"Existing","existing-batch",[alice],True),201)
    assert path.is_file()
    assert data(client.get("/api/asins?out=existing-batch",headers=h["alice"]))[0]["title"] == "Existing legacy product"
    assert create_seller(client,h["admin"],"Duplicate","EXISTING-BATCH",[]).status_code == 409
    for folder in ("../escape", "a/b", "CON.txt", ASIN, ""):
        assert create_seller(client,h["admin"],"Bad",folder,[]).status_code == 422
    assert create_seller(client,h["admin"],"Bad","seller-new",[admin["id"]]).status_code == 422
    assert create_seller(client,h["alice"],"Bad","seller-new",[]).status_code == 403
    assert client.post("/api/outputs",headers=h["alice"],json={"name":"folder-new"}).status_code == 403
    assert client.post("/api/settings",headers=h["admin"],json={"settings":{"output":{"root":"different-root"}}}).status_code == 409
    assert client.post(f"/api/sellers/{seller['id']}/update",headers=h["admin"],
                       json={"name":"Renamed","active":True,"employeeIds":[alice],"folder":"different"}).status_code == 422
    current = f"/api/users/{alice}/update"
    data(client.post(current,headers=h["admin"],json={"name":"Alice","active":False,"role":"employee"}))
    assert client.get("/api/outputs",headers=h["alice"]).status_code == 401
    data(client.post(current,headers=h["admin"],json={"name":"Alice","active":True,"role":"employee"}))
    alice_new = token(client,"alice")
    assert data(client.get("/api/sellers",headers=alice_new)) == []
    assert client.get("/api/asins?out=existing-batch",headers=alice_new).status_code == 403


def test_tracking_isolation_and_reparse_point_rejection(setup_sellers):
    client, app, cfg, admin, employees, h = setup_sellers
    a, b = register_pair(client,employees,h)
    ca, cb = scoped(cfg,"seller-a"), scoped(cfg,"seller-b")
    ca.asin_dir(ASIN).mkdir()
    cb.asin_dir(ASIN).mkdir()
    build_tracker(cfg).upsert({"asin":ASIN,"product_title":"global secret","status":"failed"})
    build_tracker(ca).upsert({"asin":ASIN,"product_title":"A tracking","status":"pending"})
    build_tracker(cb).upsert({"asin":ASIN,"product_title":"B tracking","status":"pending"})
    assert tracking_csv_path(ca) != tracking_csv_path(cb) != tracking_csv_path(cfg)
    assert data(client.get("/api/asins?out=seller-a",headers=h["alice"]))[0]["title"] == "A tracking"
    assert data(client.get("/api/asins?out=seller-b",headers=h["bob"]))[0]["title"] == "B tracking"
    # Missing local metadata must not fall back to the global tracker.
    tracking_csv_path(ca).unlink()
    assert data(client.get("/api/asins?out=seller-a",headers=h["alice"]))[0]["title"] == ""
    link = ca.out_root()/"B012345679"
    try:
        link.symlink_to(cb.asin_dir(ASIN),target_is_directory=True)
    except (OSError, NotImplementedError):
        return  # Windows may not allow test-runner symlink creation.
    assert client.get("/api/asins/B012345679/slots?out=seller-a",headers=h["alice"]).status_code == 422
    alias = cfg.out_root()/"seller-alias"
    alias.symlink_to(cb.out_root(),target_is_directory=True)
    assert create_seller(client,h["admin"],"Alias","seller-alias",[],True).status_code == 422
    assert client.get("/api/asins?out=seller-alias",headers=h["alice"]).status_code == 403

def test_additive_migration_keeps_existing_accounts_and_sessions(tmp_path):
    import sqlite3
    db_path = tmp_path / "old-auth.sqlite3"
    original = AuthStore(db_path)
    admin = original.create_user("admin","Existing admin",PASSWORD,"admin",bootstrap=True)
    session = original.login("admin",PASSWORD,"127.0.0.1")["token"]
    # Simulate the Phase 1.1 schema: the accounts and sessions already exist.
    with sqlite3.connect(db_path) as db:
        for table in ("seller_audit","seller_members","sellers"):
            db.execute("DROP TABLE " + table)
    upgraded = AuthStore(db_path)
    assert upgraded.session(session)["id"] == admin["id"]
    from src.sellers import SellerStore
    assert SellerStore(upgraded).list(admin["id"]) == []


def test_admin_can_cancel_job_if_registered_directory_is_missing(setup_sellers):
    client, app, cfg, admin, employees, h = setup_sellers
    a, _ = register_pair(client,employees,h)
    jobid = data(client.post("/api/asins",headers=h["alice"],json={"asins":[ASIN],"out":"seller-a"}),202)["jobId"]
    cfg.out_root().joinpath("seller-a").rmdir()
    assert client.get("/api/asins?out=seller-a",headers=h["alice"]).status_code == 409
    assert client.post("/api/outputs",headers=h["admin"],json={"name":"seller-a"}).status_code == 409
    assert data(client.post("/api/jobs/control",headers=h["admin"],json={"jobId":jobid,"action":"cancel"}))["status"] == "cancelled"
    assert data(update(client,h["admin"],a,active=False))["active"] is False


def test_marketplace_preview_and_queue_enforce_seller_and_profile(setup_sellers):
    client, app, cfg, admin, employees, h = setup_sellers
    register_pair(client, employees, h)
    bundle(scoped(cfg, "seller-a"), "Women's kurta", "red")
    bundle(scoped(cfg, "seller-b"), "Running shoes", "blue")
    request = {"asins": [ASIN], "marketplace": "myntra", "out": "seller-a"}
    response = client.post("/api/generation/preview", headers=h["alice"], json=request)
    profile = data(response)[0]
    assert profile["category"] == "apparel"
    assert profile["ratio"] == "3:4"
    assert len(profile["slots"]) == 30
    standard = data(client.post("/api/generation/preview", headers=h["alice"], json={**request, "qualityTier": "standard"}))[0]
    assert (standard["width"], standard["height"]) == (1080, 1440)
    assert standard["profileDigest"] != profile["profileDigest"]
    too_many = {"slotSelections": {ASIN: [s["id"] for s in profile["slots"][:9]]}, "profileDigests": {ASIN: profile["profileDigest"]}}
    assert client.post("/api/generate", headers=h["alice"], json={**request, **too_many}).status_code == 422
    assert client.post("/api/generation/preview", headers=h["bob"], json=request).status_code == 403
    payload = {**request, "slotSelections": {ASIN: [profile["mainSlot"]]}, "profileDigests": {ASIN: profile["profileDigest"]}}
    assert client.post("/api/generate", headers=h["bob"], json=payload).status_code == 403
    assert client.post("/api/generate", headers=h["alice"], json={**payload, "slotSelections": {ASIN: ["07_feature_highlight"]}}).status_code == 422
    assert client.post("/api/generate", headers=h["alice"], json={**payload, "profileDigests": {ASIN: "stale"}}).status_code == 409
    job = data(client.post("/api/generate", headers=h["alice"], json=payload), 202)
    record = data(client.get(f"/api/jobs/{job['jobId']}", headers=h["alice"]))
    assert record["marketplace"] == "myntra"
    assert client.get(f"/api/asins/{ASIN}/slots?out=seller-a&marketplace=myntra", headers=h["bob"]).status_code == 403
    assert client.post("/api/download", headers=h["bob"], json=request).status_code == 403


def test_marketplace_review_download_and_legacy_outputs_are_separate(setup_sellers):
    from src.marketplaces import scoped_market_config
    client, app, cfg, admin, employees, h = setup_sellers
    register_pair(client, employees, h)
    base = scoped(cfg, "seller-a")
    legacy = bundle(base, "Cooking pan", "red")
    legacy_bytes = legacy.read_bytes()
    market = scoped_market_config(base, ASIN, "amazon")
    directory = market.asin_dir(ASIN)
    generated = directory / "generated"
    generated.mkdir(parents=True)
    product = ProductData.from_dict(read_json(base.asin_dir(ASIN) / "product.json"))
    refs = [image_fingerprint(p) for p in (base.asin_dir(ASIN) / "base_images").iterdir()]
    prompts, _ = build_bundle(product, directory, market)
    slot_id = market.get("studio.marketplace_profile")["mainSlot"]
    path = generated / f"{slot_id}.png"
    Image.new("RGB", (2000, 2400), "blue").save(path)
    record = {"status": "ok", "file": f"generated/{slot_id}.png", "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
              "image_fingerprint": image_fingerprint(path), "input_digest": compute_input_digest(market, prompts[0], refs)}
    write_json(directory / "manifest.json", {"asin": ASIN, "source_digest": compute_source_digest(product, refs),
                                             "slots": {slot_id: record}})
    query = "?out=seller-a&marketplace=amazon"
    slots = data(client.get(f"/api/asins/{ASIN}/slots{query}", headers=h["alice"]))
    assert slots[0]["status"] == "completed" and "marketplace=amazon" in slots[0]["imageUrl"]
    reviewed = data(client.post(f"/api/asins/{ASIN}/review{query}", headers=h["alice"],
                               json={"approved": True, "slot_ids": [slot_id]}))
    assert reviewed[0]["reviewStatus"] == "approved"
    assert data(client.get(f"/api/asins/{ASIN}/slots?out=seller-a", headers=h["alice"]))[0]["reviewStatus"] == "pending"
    archive = client.post("/api/download", headers=h["alice"],
                          json={"asins": [ASIN], "marketplace": "amazon", "out": "seller-a", "approvedOnly": True})
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        assert z.namelist() == [f"{ASIN}/amazon/{ASIN}.MAIN.jpg"]
        with Image.open(io.BytesIO(z.read(z.namelist()[0]))) as image:
            assert image.format == "JPEG" and image.size == (2000, 2400)
    assert legacy.read_bytes() == legacy_bytes
    assert client.get(f"/api/asins/{ASIN}/slots{query}", headers=h["bob"]).status_code == 403
    # Re-scrape changed source data invalidates only market lineage, not file bytes.
    product.title = "Changed source"
    write_json(base.asin_dir(ASIN) / "product.json", product.to_dict())
    assert data(client.get(f"/api/asins/{ASIN}/slots{query}", headers=h["alice"]))[0]["status"] == "stale"


def test_shared_examples_authorization_review_and_multi_market_export(setup_sellers):
    import base64
    from src.marketplaces import scoped_master_config
    client, app, cfg, admin, employees, h = setup_sellers
    register_pair(client, employees, h)
    base = scoped(cfg, "seller-a")
    bundle(base, "Cooking pan", "red")
    bundle(scoped(cfg, "seller-b"), "Other pan", "green")
    request = {"asins": [ASIN], "marketplace": "amazon", "out": "seller-a"}
    before = data(client.post("/api/generation/preview", headers=h["alice"], json=request))[0]
    buffer = io.BytesIO()
    Image.new("RGB", (300, 400), "blue").save(buffer, "PNG")
    value = {"content": base64.b64encode(buffer.getvalue()).decode()}
    url = f"/api/asins/{ASIN}/shots/shot_white/examples"
    assert client.post(url+"?out=seller-a", headers=h["bob"], json=value).status_code == 403
    example = data(client.post(url+"?out=seller-a", headers=h["alice"], json=value))[0]
    assert client.get(url+"/"+example["id"]+"?out=seller-a", headers=h["bob"]).status_code == 403
    updated = data(client.post("/api/generation/preview", headers=h["alice"], json=request))[0]
    assert updated["profileDigest"] != before["profileDigest"]
    assert next(s for s in updated["slots"] if s["id"] == "shot_white")["examples"][0]["id"] == example["id"]
    assert client.post("/api/generate", headers=h["alice"], json={**request, "slotSelections": {ASIN: ["shot_white"]}, "profileDigests": {ASIN: before["profileDigest"]}}).status_code == 409
    master = scoped_master_config(base, ASIN)
    directory = master.asin_dir(ASIN)
    product = ProductData.from_dict(read_json(base.asin_dir(ASIN) / "product.json"))
    refs = [image_fingerprint(p) for p in (base.asin_dir(ASIN) / "base_images").iterdir()]
    prompts, _ = build_bundle(product, directory, master, selected_ids=["shot_white"])
    path = directory / "generated/shot_white.png"
    path.parent.mkdir(parents=True)
    Image.new("RGB", (2250, 3000), "blue").save(path)
    record = {"status": "ok", "file": "generated/shot_white.png", "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
              "image_fingerprint": image_fingerprint(path), "input_digest": compute_input_digest(master, prompts[0], refs)}
    write_json(directory / "manifest.json", {"asin": ASIN, "source_digest": compute_source_digest(product, refs), "slots": {"shot_white": record}})
    for market in ("amazon", "flipkart"):
        slots = data(client.get(f"/api/asins/{ASIN}/slots?out=seller-a&marketplace={market}", headers=h["alice"]))
        assert next(s for s in slots if s["id"] == "shot_white")["status"] == "completed"
    data(client.post(f"/api/asins/{ASIN}/review?out=seller-a&marketplace=amazon", headers=h["alice"],
                     json={"approved": True, "slot_ids": ["shot_white"]}))
    slots = data(client.get(f"/api/asins/{ASIN}/slots?out=seller-a&marketplace=flipkart", headers=h["alice"]))
    assert next(s for s in slots if s["id"] == "shot_white")["reviewStatus"] == "approved"
    payload = {"asins": [ASIN], "out": "seller-a", "approvedOnly": True, "exportTargets": [
        {"marketplace": "amazon", "qualityTier": "standard"}, {"marketplace": "flipkart", "qualityTier": "highRes"}]}
    assert client.post("/api/download", headers=h["bob"], json=payload).status_code == 403
    summary = data(client.get(f"/api/asins/{ASIN}?out=seller-a", headers=h["alice"]))
    assert summary["slotsCompleted"] == 1 and summary["slotsTotal"] == 1
    default_slots = data(client.get(f"/api/asins/{ASIN}/slots?out=seller-a", headers=h["alice"]))
    assert any(s["id"] == "shot_white" and s["status"] == "completed" for s in default_slots)
    assert client.post("/api/download", headers=h["alice"], json={**payload, "requireMain": True}).status_code == 422
    before_bytes = path.read_bytes()
    archive = client.post("/api/download", headers=h["alice"], json=payload)
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        assert len(z.namelist()) == 2
        dimensions = {name.split("/")[1]: Image.open(io.BytesIO(z.read(name))).size for name in z.namelist()}
        assert dimensions == {"amazon": (1600, 1920), "flipkart": (1800, 2400)}
    assert path.read_bytes() == before_bytes
    data(client.post(url+"/remove?out=seller-a", headers=h["alice"], json={"id": example["id"]}))
    slots = data(client.get(f"/api/asins/{ASIN}/slots?out=seller-a&marketplace=amazon", headers=h["alice"]))
    assert next(s for s in slots if s["id"] == "shot_white")["status"] == "stale"

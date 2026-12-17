"""Offline contract/security regressions for the actual HTTP application."""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml
from fastapi.testclient import TestClient
from PIL import Image

from src.auth import AuthStore, auth_path
from src.api_server import create_app
from src.config import Config
from src.models import ProductData
from src.pipeline import compute_input_digest, compute_source_digest
from src.prompt_gallery import SLOT_IDS
from src.prompts import build_bundle
from src.utils import PROJECT_ROOT, image_fingerprint, operation_lock, read_json, write_json

ASIN = "B012345678"
PASSWORD = "offline admin password only"


class APIContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.output = self.root / "custom-output"
        self.config_path = self.root / "config.yaml"
        self.raw = {
            "amazon": {"domain": "amazon.in", "locale": "en-IN"},
            "output": {"root": str(self.output)},
            "generation": {"provider": "gemini"},
            "gemini": {"enabled": True, "url": "https://gemini.google.com/images",
                       "browser_mode": "existing", "cdp_url": "http://127.0.0.1:9222", "aspect_ratio": "3:4"},
            "studio": {"templates": str(PROJECT_ROOT / "prompts" / "aiie_studio.yaml"),
                       "panel_width": 1536, "panel_height": 2048, "panel_aspect": "3:4"},
            "watermark": {"enabled": False},
            "sheet": {"backend": "csv", "csv_path": str(self.root / "custom-tracking.csv")},
            "private_integration": {"token": "${PRIVATE_TEST_SECRET}"},
        }
        self.save_raw()
        self.auth = AuthStore(auth_path(self.load(), self.root))
        self.admin = self.auth.create_user("admin", "Test Admin", PASSWORD, "admin", bootstrap=True)
        self.app = create_app(config_loader=self.load, project_root=self.root, start_worker=False)
        self.client = TestClient(self.app, base_url="https://testserver")
        self.client.__enter__()
        login = self.client.post("/api/auth/login", json={"username": "admin", "password": PASSWORD})
        self.assertEqual(login.status_code, 200, login.text)
        self.headers = {"Authorization": f"Bearer {login.json()['data']['token']}"}

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def save_raw(self):
        self.config_path.write_text(yaml.safe_dump(self.raw), encoding="utf-8")

    def load(self):
        return Config(yaml.safe_load(self.config_path.read_text(encoding="utf-8")), self.config_path)

    def bundle(self, count=8):
        directory = self.output / ASIN
        generated = directory / "generated"
        generated.mkdir(parents=True, exist_ok=True)
        bases = directory / "base_images"
        bases.mkdir(exist_ok=True)
        for index in range(3):
            Image.new("RGB", (600, 800), (10 + index * 20, 0, 200)).save(bases / f"{index:02}.png")
        refs = [image_fingerprint(path) for path in sorted(bases.iterdir())]
        product = ProductData(asin=ASIN, title="Actual product", brand="Actual brand", category="Home & Kitchen", scrape_status="ok")
        cfg = self.load()
        prompts, _ = build_bundle(product, directory, cfg)
        slots = {}
        for index, slot_id in enumerate(SLOT_IDS[:count]):
            path = generated / f"{slot_id}.png"
            Image.new("RGB", (1536, 2048), (index * 20, 30, 100)).save(path)
            slots[slot_id] = {"status": "ok", "file": f"generated/{slot_id}.png",
                              "at": "2024-01-01T10:00:00+00:00",
                              "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                              "image_fingerprint": image_fingerprint(path), "input_digest": compute_input_digest(cfg, prompts[index], refs),
                              "generation_digest": compute_input_digest(cfg, prompts[index], refs, include_watermark=False),
                              "watermark": {"status": "removed" if index < 2 else "no-mark"}}
        write_json(directory / "manifest.json", {"asin": ASIN, "created_at": "2024-01-01T10:00:00+00:00",
                   "updated_at": "2024-01-01T10:00:00+00:00", "slots": slots,
                   "source_digest": compute_source_digest(product, refs), "product": product.to_dict(),
                   "stages": {"generate": {"status": "ok", "at": "2024-01-01T10:00:00+00:00"}}})
        write_json(directory / "product.json", product.to_dict())
        return directory

    def test_fresh_start_creates_configured_output_and_requires_authentication(self):
        self.assertTrue(self.output.is_dir())
        self.assertFalse((self.root / "output").exists())
        for route in ("/api/asins", "/api/jobs", "/api/stats", "/api/settings", "/api/health"):
            response = self.client.get(route)
            self.assertEqual(response.status_code, 401, route)
            self.assertFalse(response.json()["success"])
        self.assertEqual(self.client.get("/api/jobs", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/images/anything").status_code, 404)

    def test_untrusted_origin_cannot_preflight_processing(self):
        response = self.client.options("/api/generate", headers={
            "Origin": "https://untrusted.example", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type"})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("access-control-allow-origin", response.headers)

    def test_invalid_asins_and_slot_ids_never_enter_queue(self):
        for asin in ("../../outside", "/tmp/outside", "B0", "B01234567/", "B01234567\\"):
            response = self.client.post("/api/generate", json={"asins": [asin]}, headers=self.headers)
            self.assertEqual(response.status_code, 422)
        response = self.client.post("/api/generate", json={"asins": [ASIN], "onlySlots": ["../secret"]}, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        response = self.client.post("/api/generate", json={"asins": [ASIN], "onlySlots": ["unknown_slot"]}, headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get("/api/jobs", headers=self.headers).json()["data"], [])

    def test_generation_and_controls_have_truthful_durable_contract(self):
        response = self.client.post("/api/generate", json={"asins": [ASIN.lower(), ASIN]}, headers=self.headers)
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["data"]["jobId"]
        self.assertIsInstance(job_id, str)
        job = self.client.get(f"/api/jobs/{job_id}", headers=self.headers).json()["data"]
        self.assertEqual(job["asins"], [ASIN])
        self.assertNotIn("payload", job)
        for action, expected in (("pause", "paused"), ("resume", "queued"), ("cancel", "cancelled")):
            response = self.client.post("/api/jobs/control", json={"jobId": job_id, "action": action}, headers=self.headers)
            self.assertEqual(response.json()["data"]["status"], expected)
        response = self.client.post("/api/jobs/control", json={"jobId": job_id, "action": "pause"}, headers=self.headers)
        self.assertEqual(response.status_code, 409)
        retry = self.client.post("/api/jobs/control", json={"jobId": job_id, "action": "retry"}, headers=self.headers).json()["data"]
        self.assertNotEqual(retry["id"], job_id)
        self.assertEqual(retry["retryOf"], job_id)

    def test_scrape_queues_generation_only_for_successful_asins_when_enabled(self):
        failed_asin = "B023456789"
        manager = self.app.state.jobs
        results = {
            ASIN: ProductData(asin=ASIN, scrape_status="ok"),
            failed_asin: ProductData(asin=failed_asin, scrape_status="failed"),
        }
        for enabled in (False, True):
            self.raw["studio"]["auto_generate_after_scrape"] = enabled
            self.save_raw()
            response = self.client.post("/api/asins", json={"asins": [ASIN, failed_asin],
                                        "out": "seller-a"}, headers=self.headers)
            self.assertEqual(response.status_code, 202)
            parent_id = response.json()["data"]["jobId"]
            claimed = manager.store.claim()
            self.assertEqual(claimed["id"], parent_id)
            with patch("src.api_server.Pipeline.scrape", return_value=results), \
                    patch("src.api_server.Pipeline.generate") as generate:
                manager._run_one(claimed)
                generate.assert_not_called()
            parent = self.client.get(f"/api/jobs/{parent_id}", headers=self.headers).json()["data"]
            self.assertEqual(parent["status"], "partial")
            if enabled:
                child = manager.store.get(parent["childJobId"])
                self.assertEqual(child["kind"], "generate")
                self.assertEqual(child["status"], "queued")
                self.assertEqual(child["asins"], [ASIN])
                self.assertEqual(child["parentJobId"], parent_id)
                self.assertEqual(child["payload"]["out"], "seller-a")
            else:
                self.assertIsNone(parent["childJobId"])

    def test_settings_preserve_raw_secrets_and_reject_unsupported_values(self):
        before = self.client.get("/api/settings", headers=self.headers).json()["data"]
        self.assertNotIn("private_integration", before)
        self.assertEqual(before["generation"]["provider"], "gemini")
        self.assertEqual(self.client.post("/api/settings", json=before, headers=self.headers).status_code, 422)
        for settings in ({"generation": {"provider": "unknown"}}, {"gemini": {"cdpUrl": "http://169.254.169.254:80"}},
                         {"gemini": {"cdpUrl": "http://127.0.0.1:9222@remote.example:80"}}, {"studio": {"panelCount": 6}},
                         {"studio": {"panelWidth": 1600, "panelHeight": 1920}}, {"api": {"auth_token": "replace"}},
                         {"output": {"keepBaseImages": False}}):
            response = self.client.post("/api/settings", json={"settings": settings}, headers=self.headers)
            self.assertEqual(response.status_code, 422, response.text)
        response = self.client.post("/api/settings", json={"settings": {"generation": {"provider": "chatgpt"}}}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["generation"]["provider"], "chatgpt")
        response = self.client.post("/api/settings", json={"settings": {"generation": {"provider": "gemini"}, "gemini": {"slotRetries": 3}}}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["gemini"]["slotRetries"], 3)
        raw = yaml.safe_load(self.config_path.read_text())
        self.assertEqual(raw["private_integration"]["token"], "${PRIVATE_TEST_SECRET}")
        self.assertEqual(self.client.get("/api/settings", headers=self.headers).json()["data"]["gemini"]["slotRetries"], 3)

    def test_invalid_watermark_settings_produce_validation_error_not_server_crash(self):
        before = self.config_path.read_bytes()
        response = self.client.post(
            "/api/settings",
            json={"settings": {"watermark": {"enabled": True, "engineDir": ""}}},
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("watermark.engine_dir", response.json()["error"])
        self.assertEqual(self.config_path.read_bytes(), before)

    def test_plain_health_route_is_minimal_liveness_without_secrets(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertNotIn("token", response.text.lower())
        self.assertEqual(self.client.get("/api/health").status_code, 401)

    def test_settings_cannot_change_while_queued_work_exists(self):
        self.client.post("/api/generate", json={"asins": [ASIN]}, headers=self.headers)
        response = self.client.post("/api/settings", json={"settings": {"output": {"root": "elsewhere"}}}, headers=self.headers)
        self.assertEqual(response.status_code, 409)

    def test_settings_and_reviews_cannot_race_an_external_cli_pipeline(self):
        self.bundle(count=1)
        with operation_lock(self.load()):
            response = self.client.post("/api/settings", json={"settings": {"gemini": {"slotRetries": 1}}}, headers=self.headers)
            self.assertEqual(response.status_code, 409)
            response = self.client.post(f"/api/asins/{ASIN}/review", json={"approved": True}, headers=self.headers)
            self.assertEqual(response.status_code, 409)

    def test_out_folder_scopes_listing_slots_images_and_rejects_escapes(self):
        directory = self.bundle()
        scoped = self.output / "seller-a" / ASIN
        scoped.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(directory), str(scoped))
        self.assertEqual(self.client.get("/api/asins", headers=self.headers).json()["data"], [])
        folders = self.client.get("/api/outputs", headers=self.headers).json()["data"]["folders"]
        self.assertEqual(folders, ["seller-a"])
        rows = self.client.get("/api/asins?out=seller-a", headers=self.headers).json()["data"]
        self.assertEqual([row["asin"] for row in rows], [ASIN])
        slot = self.client.get(f"/api/asins/{ASIN}/slots?out=seller-a",
                               headers=self.headers).json()["data"][0]
        self.assertIn("?out=seller-a", slot["imageUrl"])
        self.assertEqual(self.client.get(slot["imageUrl"], headers=self.headers).status_code, 200)
        for bad in ("../escape", "a/b", "CON"):
            self.assertEqual(self.client.get(f"/api/asins?out={bad}",
                                             headers=self.headers).status_code, 422)
            self.assertEqual(self.client.post("/api/generate",
                                              json={"asins": [ASIN], "out": bad},
                                              headers=self.headers).status_code, 422)

    def test_output_folder_can_be_created_listed_and_cannot_escape(self):
        self.bundle()
        self.assertEqual(self.client.post("/api/outputs", json={"name": "seller-b"}).status_code, 401)
        created = self.client.post("/api/outputs", json={"name": "seller-b"}, headers=self.headers)
        self.assertEqual(created.status_code, 201, created.text)
        self.assertTrue((self.output / "seller-b").is_dir())
        data = created.json()["data"]
        self.assertEqual((data["created"], data["folders"]), ("seller-b", ["seller-b"]))
        # One product lives in the default folder, none in the new one yet.
        self.assertEqual(data["defaultProducts"], 1)
        self.assertEqual(data["details"], [{"name": "seller-b", "products": 0}])
        again = self.client.post("/api/outputs", json={"name": "seller-b"}, headers=self.headers)
        self.assertEqual(again.status_code, 201)
        self.assertIn("already exists", again.json()["message"])
        for bad in ("../escape", "a/b", "a\\b", "CON", ".hidden", "", "B012345678"):
            response = self.client.post("/api/outputs", json={"name": bad}, headers=self.headers)
            self.assertEqual(response.status_code, 422, bad)
        self.assertFalse((self.root / "escape").exists())

    def test_download_packs_only_current_completed_images(self):
        import io
        import zipfile

        directory = self.bundle()
        self.assertEqual(self.client.post("/api/download", json={"asins": [ASIN]}).status_code, 401)
        response = self.client.post("/api/download", json={"asins": [ASIN]}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/zip")
        self.assertIn(f"images-{ASIN}.zip", response.headers["content-disposition"])
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            self.assertEqual(sorted(bundle.namelist()), [f"{ASIN}/{slot}.png" for slot in SLOT_IDS])
            first = bundle.read(f"{ASIN}/{SLOT_IDS[0]}.png")
        self.assertEqual(first, (directory / "generated" / f"{SLOT_IDS[0]}.png").read_bytes())

        chosen = self.client.post("/api/download", headers=self.headers,
                                  json={"asins": [ASIN], "slotIds": [SLOT_IDS[1], SLOT_IDS[4]]})
        with zipfile.ZipFile(io.BytesIO(chosen.content)) as bundle:
            self.assertEqual(sorted(bundle.namelist()),
                             [f"{ASIN}/{SLOT_IDS[1]}.png", f"{ASIN}/{SLOT_IDS[4]}.png"])

        # Nothing is approved yet, and a file changed after validation is never shipped.
        none = self.client.post("/api/download", headers=self.headers,
                                json={"asins": [ASIN], "approvedOnly": True})
        self.assertEqual(none.status_code, 404)
        self.assertIn("No approved images", none.json()["error"])
        self.client.post(f"/api/asins/{ASIN}/review", headers=self.headers,
                         json={"approved": True, "slot_ids": [SLOT_IDS[0]]})
        approved = self.client.post("/api/download", headers=self.headers,
                                    json={"asins": [ASIN], "approvedOnly": True})
        with zipfile.ZipFile(io.BytesIO(approved.content)) as bundle:
            self.assertEqual(bundle.namelist(), [f"{ASIN}/{SLOT_IDS[0]}.png"])
        Image.new("RGB", (1536, 2048), "white").save(directory / "generated" / f"{SLOT_IDS[2]}.png")
        changed = self.client.post("/api/download", json={"asins": [ASIN]}, headers=self.headers)
        with zipfile.ZipFile(io.BytesIO(changed.content)) as bundle:
            self.assertNotIn(f"{ASIN}/{SLOT_IDS[2]}.png", bundle.namelist())
            self.assertEqual(len(bundle.namelist()), 7)

        missing = self.client.post("/api/download", json={"asins": ["B0MISSING1"]}, headers=self.headers)
        self.assertEqual(missing.status_code, 404)
        for bad in ({"asins": ["../x"]}, {"asins": [ASIN], "out": "../x"}, {"asins": [ASIN], "slotIds": ["../x"]}):
            self.assertEqual(self.client.post("/api/download", json=bad, headers=self.headers).status_code, 422)

    def test_plan_endpoint_reports_planner_model_and_panel_prompts(self):
        self.assertEqual(self.client.get(f"/api/asins/{ASIN}/plan", headers=self.headers).status_code, 404)
        self.bundle()
        plan = self.client.get(f"/api/asins/{ASIN}/plan", headers=self.headers).json()["data"]
        self.assertEqual(plan["plannedBy"], "local")
        self.assertEqual([panel["id"] for panel in plan["panels"]], list(SLOT_IDS))
        self.assertTrue(all(panel["prompt"] and panel["promptSource"] for panel in plan["panels"]))
        self.assertIn("modelCard", plan)

    def test_actual_manifest_statistics_not_reference_or_fixed_counts(self):
        directory = self.bundle()
        response = self.client.get("/api/stats", headers=self.headers).json()["data"]
        self.assertEqual(response["totalImagesGenerated"], 8)
        self.assertEqual(response["slotsOk"], 8)
        self.assertEqual(response["watermarkRemoved"], 2)
        self.assertEqual(response["completedToday"], 0)
        self.assertEqual(response["reviewPending"], 8)
        self.assertEqual(response["reviewApproved"], 0)
        record = self.client.get("/api/asins", headers=self.headers).json()["data"][0]
        self.assertEqual(record["imageCount"], 3)
        (directory / "generated" / f"{SLOT_IDS[0]}.png").unlink()
        response = self.client.get("/api/stats", headers=self.headers).json()["data"]
        self.assertEqual(response["totalImagesGenerated"], 7)
        self.assertEqual(response["slotsFailed"], 1)

    def test_authenticated_binary_image_and_manifest_escape_blocking(self):
        directory = self.bundle(count=1)
        route = f"/api/asins/{ASIN}/slots/{SLOT_IDS[0]}/image"
        self.assertEqual(self.client.get(route).status_code, 401)
        response = self.client.get(route, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertTrue(response.content.startswith(b"\x89PNG"))
        outside = self.root / "outside.png"
        Image.new("RGB", (20, 20)).save(outside)
        manifest = read_json(directory / "manifest.json")
        manifest["slots"][SLOT_IDS[0]]["file"] = str(outside)
        write_json(directory / "manifest.json", manifest)
        self.assertEqual(self.client.get(route, headers=self.headers).status_code, 404)
        link = directory / "generated" / "outside.png"
        link.symlink_to(outside)
        manifest["slots"][SLOT_IDS[0]]["file"] = "generated/outside.png"
        write_json(directory / "manifest.json", manifest)
        self.assertEqual(self.client.get(route, headers=self.headers).status_code, 404)

    def test_review_cannot_approve_missing_output_and_becomes_stale_when_bytes_change(self):
        directory = self.bundle(count=1)
        route = f"/api/asins/{ASIN}/review"
        response = self.client.post(route, json={"approved": True, "notes": "Product checked", "slot_ids": [SLOT_IDS[0]]}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"][0]["reviewStatus"], "approved")
        self.assertIn("approved", (directory / "README.md").read_text())
        path = directory / "generated" / f"{SLOT_IDS[0]}.png"
        Image.new("RGB", (1536, 2048), "blue").save(path)
        response = self.client.get(f"/api/asins/{ASIN}/slots", headers=self.headers)
        self.assertEqual(response.json()["data"][0]["reviewStatus"], "pending")
        path.unlink()
        response = self.client.post(route, json={"approved": True, "slot_ids": [SLOT_IDS[0]]}, headers=self.headers)
        self.assertEqual(response.status_code, 409)

    def test_health_separates_cdp_availability_from_unverified_authentication(self):
        with patch("src.api_server._probe_cdp", return_value=True):
            response = self.client.get("/api/health", headers=self.headers).json()["data"]
        self.assertEqual(response["gemini"]["status"], "reachable")
        self.assertEqual(response["gemini"]["authentication"], "unverified")
        self.assertEqual(response["scraper"]["status"], "unverified")
        self.assertEqual(response["watermark"]["status"], "disabled")

    def test_legacy_corrupt_and_failed_source_outputs_never_count_as_completed(self):
        directory = self.bundle(count=1)
        manifest = read_json(directory / "manifest.json")
        original_digest = manifest["slots"][SLOT_IDS[0]].pop("input_digest")
        write_json(directory / "manifest.json", manifest)
        slots = self.client.get(f"/api/asins/{ASIN}/slots", headers=self.headers).json()["data"]
        self.assertEqual(slots[0]["status"], "stale")
        self.assertEqual(self.client.get("/api/stats", headers=self.headers).json()["data"]["totalImagesGenerated"], 0)
        manifest["slots"][SLOT_IDS[0]]["input_digest"] = original_digest
        write_json(directory / "manifest.json", manifest)
        path = directory / "generated" / f"{SLOT_IDS[0]}.png"
        slots = self.client.get(f"/api/asins/{ASIN}/slots", headers=self.headers).json()["data"]
        self.assertEqual(slots[0]["status"], "completed")
        original_version = slots[0]["imageVersion"]
        original_stat = path.stat()
        damaged = bytearray(path.read_bytes())
        damaged[len(damaged) // 2] ^= 0xFF
        path.write_bytes(damaged)
        os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        real_stat = Path.stat

        def unchanged_stat(candidate, *args, **kwargs):
            # Windows keeps creation time after a same-size edit with restored mtime.
            return original_stat if candidate == path else real_stat(candidate, *args, **kwargs)

        with patch.object(Path, "stat", unchanged_stat):
            slots = self.client.get(f"/api/asins/{ASIN}/slots", headers=self.headers).json()["data"]
        self.assertEqual(slots[0]["status"], "failed")
        self.assertNotEqual(slots[0]["imageVersion"], original_version)
        self.bundle(count=1)
        self.client.post(f"/api/asins/{ASIN}/review", json={"approved": True, "slot_ids": [SLOT_IDS[0]]}, headers=self.headers)
        manifest = read_json(directory / "manifest.json")
        manifest["status"] = "failed"
        manifest["stages"]["scrape"] = {"status": "failed", "error": "Fresh scrape failed"}
        write_json(directory / "manifest.json", manifest)
        slots = self.client.get(f"/api/asins/{ASIN}/slots", headers=self.headers).json()["data"]
        self.assertEqual(slots[0]["status"], "stale")
        self.assertEqual(slots[0]["reviewStatus"], "pending")
        self.assertEqual(self.client.get("/api/stats", headers=self.headers).json()["data"]["reviewApproved"], 0)

    def test_noncanonical_manifest_slots_do_not_inflate_totals(self):
        directory = self.bundle(count=1)
        manifest = read_json(directory / "manifest.json")
        manifest["slots"]["not_a_supported_slot"] = dict(manifest["slots"][SLOT_IDS[0]])
        write_json(directory / "manifest.json", manifest)
        response = self.client.get("/api/stats", headers=self.headers).json()["data"]
        self.assertEqual(response["totalImagesGenerated"], 1)
        slots = self.client.get(f"/api/asins/{ASIN}/slots", headers=self.headers).json()["data"]
        self.assertEqual(len(slots), 8)
        self.assertNotIn("not_a_supported_slot", [slot["id"] for slot in slots])

    def test_changed_product_reference_or_saved_prompt_invalidates_review_without_writes(self):
        for changed in ("product", "reference", "prompt"):
            with self.subTest(changed=changed):
                directory = self.bundle(count=1)
                route = f"/api/asins/{ASIN}/review"
                reviewed = self.client.post(route, json={"approved": True, "slot_ids": [SLOT_IDS[0]]}, headers=self.headers)
                self.assertEqual(reviewed.status_code, 200)
                if changed == "product":
                    path = directory / "product.json"
                    product = read_json(path)
                    product["title"] = "Different product"
                    write_json(path, product)
                elif changed == "reference":
                    Image.new("RGB", (600, 800), "purple").save(directory / "base_images" / "00.png")
                else:
                    path = directory / "prompts" / "prompts.json"
                    prompts = read_json(path)
                    prompts["slots"][0]["prompt"] += " Changed brief."
                    write_json(path, prompts)
                manifest_before = (directory / "manifest.json").read_bytes()
                slot = self.client.get(f"/api/asins/{ASIN}/slots", headers=self.headers).json()["data"][0]
                self.assertEqual(slot["status"], "stale")
                self.assertEqual(slot["reviewStatus"], "pending")
                response = self.client.post(route, json={"approved": True, "slot_ids": [SLOT_IDS[0]]}, headers=self.headers)
                self.assertEqual(response.status_code, 409)
                self.assertEqual((directory / "manifest.json").read_bytes(), manifest_before)

    def test_disabled_watermark_is_not_falsely_queued_or_reported_cleaned(self):
        response = self.client.post("/api/watermark/clean", json={"asins": [ASIN]}, headers=self.headers)
        self.assertEqual(response.status_code, 409)

    def test_queued_watermark_reconciles_bytes_progress_and_manual_approval(self):
        directory = self.bundle(count=1)
        reviewed = self.client.post(f"/api/asins/{ASIN}/review", json={"approved": True, "slot_ids": [SLOT_IDS[0]]}, headers=self.headers)
        self.assertEqual(reviewed.status_code, 200)
        response = self.client.post("/api/settings", json={"settings": {"watermark": {
            "enabled": True, "engineDir": str(self.root / "external-engine")}}}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        before = self.client.get(f"/api/asins/{ASIN}/slots", headers=self.headers).json()["data"][0]
        self.assertEqual(before["status"], "stale")
        def cleaner(path, _cfg):
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            before_pixels = image_fingerprint(path)
            Image.new("RGB", (1536, 2048), "green").save(path)
            return {"status": "removed", "original_sha256": before, "input_sha256": before,
                    "input_image_fingerprint": before_pixels,
                    "output_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        app = create_app(config_loader=self.load, project_root=self.root)
        with patch("src.api_server.clean_generated_image", side_effect=cleaner), TestClient(app, base_url="https://testserver") as client:
            response = client.post("/api/watermark/clean", json={"asins": [ASIN]}, headers=self.headers)
            self.assertEqual(response.status_code, 202)
            job_id = response.json()["data"]["jobId"]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                job = client.get(f"/api/jobs/{job_id}", headers=self.headers).json()["data"]
                if job["status"] in {"completed", "failed", "partial"}:
                    break
                time.sleep(0.02)
            self.assertEqual(job["status"], "completed", job)
            self.assertEqual((job["unitsCompleted"], job["unitsTotal"], job["progress"]), (1, 1, 100))
            slot = client.get(f"/api/asins/{ASIN}/slots", headers=self.headers).json()["data"][0]
            self.assertEqual(slot["status"], "completed")
            self.assertEqual(slot["reviewStatus"], "pending")
            self.assertEqual(slot["watermarkStatus"], "removed")
        saved = read_json(directory / "manifest.json")["slots"][SLOT_IDS[0]]
        self.assertEqual(saved["file_sha256"], hashlib.sha256((directory / saved["file"]).read_bytes()).hexdigest())

    def test_generation_preflight_failure_stays_failed_without_browser_use(self):
        app = create_app(config_loader=self.load, project_root=self.root)
        with TestClient(app, base_url="https://testserver") as client:
            response = client.post("/api/generate", json={"asins": [ASIN]}, headers=self.headers)
            job_id = response.json()["data"]["jobId"]
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                job = client.get(f"/api/jobs/{job_id}", headers=self.headers).json()["data"]
                if job["status"] in {"completed", "failed", "partial"}:
                    break
                time.sleep(0.02)
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["slotsFailed"], 8)
            self.assertEqual(job["slotsCompleted"], 0)
            self.assertTrue((self.output / ASIN / "manifest.json").is_file())

    def test_old_shared_token_does_not_authorize_and_database_is_private(self):
        (self.root / ".api-token").write_text("old-shared-token-for-test-only")
        with patch.dict(os.environ, {"API_TOKEN": "old-shared-token-for-test-only"}):
            response = self.client.get("/api/jobs", headers={"Authorization": "Bearer old-shared-token-for-test-only"})
            self.assertEqual(response.status_code, 401)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.auth.path.stat().st_mode), 0o600)
        with TestClient(create_app(config_loader=self.load, project_root=self.root, start_worker=False),
                        base_url="https://testserver") as client:
            self.assertEqual(client.get("/api/jobs", headers=self.headers).status_code, 200)

    def test_lan_bind_does_not_automatically_trust_http_origins(self):
        self.raw["api"] = {"host":"0.0.0.0", "allowed_origins":["https://images.example.internal"]}
        self.save_raw()
        app = create_app(config_loader=self.load, project_root=self.root, start_worker=False)
        with TestClient(app, base_url="https://testserver") as client:
            for origin, status in (("http://192.168.1.20:5173",400), ("https://images.example.internal",200)):
                response = client.options("/api/auth/login", headers={"Origin":origin,
                    "Access-Control-Request-Method":"POST","Access-Control-Request-Headers":"content-type"})
                self.assertEqual(response.status_code,status)

    def test_remote_browser_controls_require_explicit_configuration(self):
        profile = self.root / "remote-gemini-profile"
        profile.mkdir()
        self.raw["gemini"]["user_data_dir"] = str(profile)
        self.raw["api"] = {"allow_remote_browser_controls": False}
        self.save_raw()
        app = create_app(config_loader=self.load, project_root=self.root, start_worker=False)
        with TestClient(app, base_url="https://testserver", client=("192.168.1.50", 50000)) as client:
            response = client.post("/api/gemini/start", json={}, headers=self.headers)
        self.assertEqual(response.status_code, 403)
        self.assertIn("only on the computer", response.json()["error"])

        self.raw["api"]["allow_remote_browser_controls"] = True
        self.save_raw()
        app = create_app(config_loader=self.load, project_root=self.root, start_worker=False)
        with patch("src.api_server.open_automation_chrome",
                   side_effect=RuntimeError("remote action allowed")), \
             TestClient(app, base_url="https://testserver", client=("192.168.1.50", 50000)) as client:
            response = client.post("/api/gemini/start", json={}, headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertIn("remote action allowed", response.json()["error"])

    def test_gemini_connection_requires_auth_and_local_profile(self):
        for route in ("/api/gemini/connection",):
            self.assertEqual(self.client.get(route).status_code, 401)
        for route in ("/api/gemini/connect", "/api/gemini/start", "/api/gemini/verify"):
            self.assertEqual(self.client.post(route, json={}).status_code, 401)

        path = self.root / "persistent-google-chrome"
        self.raw["gemini"]["user_data_dir"] = str(path)
        self.save_raw()
        with patch("src.api_server.cdp_reachable", return_value=False):
            initial = self.client.get("/api/gemini/connection", headers=self.headers).json()["data"]
            self.assertEqual(initial["state"], "disconnected")
            self.assertFalse(initial["browserConnected"])
            self.assertFalse(initial["profileSaved"])
            self.assertFalse(initial["editorReady"])
            self.assertNotIn("cookies", initial)
            with patch("src.api_server.open_automation_chrome") as start:
                response = self.client.post("/api/gemini/start", json={}, headers=self.headers)
                self.assertEqual(response.status_code, 409)
                start.assert_not_called()

            with patch("src.api_server.open_normal_login") as login:
                response = self.client.post("/api/gemini/connect", json={}, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["data"]["state"], "sign_in_open")
                login.assert_called_once()

        path.mkdir(parents=True)
        with patch("src.api_server.cdp_reachable", return_value=True), \
             patch("src.api_server.open_automation_chrome") as launch:
            started = self.client.post("/api/gemini/start", json={}, headers=self.headers)
            self.assertEqual(started.status_code, 200, started.text)
            self.assertEqual(started.json()["data"]["state"], "browser_ready")
            launch.assert_called_once()
            with patch("src.api_server.verify_gemini_ui",
                       return_value={"state": "ready", "detail": "Gemini prompt editor visible."}) as verify:
                verified = self.client.post("/api/gemini/verify", json={}, headers=self.headers)
                self.assertEqual(verified.status_code, 200, verified.text)
                self.assertEqual(verified.json()["data"]["state"], "ready")
                self.assertTrue(verified.json()["data"]["editorReady"])
                self.assertTrue(verified.json()["data"]["checkedAt"])
                verify.assert_called_once()
            with patch("src.api_server._probe_cdp", return_value=True):
                health = self.client.get("/api/health", headers=self.headers).json()["data"]
            self.assertEqual(health["gemini"]["authentication"], "ui_ready")

        with patch("src.api_server.cdp_reachable", return_value=False):
            stale = self.client.get("/api/gemini/connection", headers=self.headers).json()["data"]
            self.assertFalse(stale["editorReady"])
            self.assertEqual(stale["state"], "disconnected")

    def test_chatgpt_provider_connection_checks_chatgpt_not_gemini(self):
        profile = self.root / "persistent-chatgpt-chrome"
        profile.mkdir()
        self.raw["generation"]["provider"] = "chatgpt"
        self.raw["chatgpt"] = {"enabled": True, "url": "https://chatgpt.com/"}
        self.raw["gemini"]["user_data_dir"] = str(profile)
        self.save_raw()
        with patch("src.api_server.cdp_reachable", return_value=False):
            initial = self.client.get("/api/gemini/connection", headers=self.headers).json()["data"]
        self.assertEqual((initial["provider"], initial["providerLabel"]), ("chatgpt", "ChatGPT"))
        self.assertIn("check ChatGPT", initial["detail"])
        self.assertNotIn("Gemini", initial["detail"])
        with patch("src.api_server.cdp_reachable", return_value=True), \
             patch("src.api_server._probe_cdp", return_value=True), \
             patch("src.api_server.verify_gemini_ui") as gemini, \
             patch("src.api_server.verify_chatgpt_ui",
                   return_value={"state": "needs_login", "detail": "ChatGPT is signed out."}) as chatgpt:
            checked = self.client.post("/api/gemini/verify", json={}, headers=self.headers)
            self.assertEqual(checked.status_code, 200, checked.text)
            self.assertEqual(checked.json()["data"]["state"], "needs_login")
            self.assertFalse(checked.json()["data"]["editorReady"])
            gemini.assert_not_called()
            chatgpt.assert_called_once()
            health = self.client.get("/api/health", headers=self.headers).json()["data"]
            self.assertEqual(health["provider"]["authentication"], "unverified")
            chatgpt.return_value = {"state": "ready", "detail": "ChatGPT's prompt editor is available."}
            self.client.post("/api/gemini/verify", json={}, headers=self.headers)
            health = self.client.get("/api/health", headers=self.headers).json()["data"]
            self.assertEqual(health["provider"]["name"], "ChatGPT")
            self.assertEqual(health["provider"]["authentication"], "ui_ready")
            # A ChatGPT check must never be reported as a verified Gemini editor.
            self.assertEqual(health["gemini"]["authentication"], "unverified")

    def test_browser_actions_reject_active_jobs_and_do_not_launch(self):
        self.client.post("/api/generate", json={"asins": [ASIN]}, headers=self.headers)
        with patch("src.api_server.open_normal_login") as login, \
             patch("src.api_server.open_automation_chrome") as launch, \
             patch("src.api_server.verify_gemini_ui") as verify:
            for action in ("connect", "start", "verify"):
                response = self.client.post("/api/gemini/" + action, json={}, headers=self.headers)
                self.assertEqual(response.status_code, 409, action)
            login.assert_not_called()
            launch.assert_not_called()
            verify.assert_not_called()

    def test_browser_launch_failure_is_actionable_and_profile_is_not_cleared(self):
        profile = self.root / "existing-gemini-profile"
        profile.mkdir()
        (profile / "sentinel.txt").write_text("keep", encoding="utf-8")
        self.raw["gemini"]["user_data_dir"] = str(profile)
        self.save_raw()
        with patch("src.api_server.cdp_reachable", return_value=False), \
             patch("src.api_server.open_automation_chrome",
                   side_effect=RuntimeError("Close ALL normal Chrome windows first.")):
            response = self.client.post("/api/gemini/start", json={}, headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertIn("Close ALL normal Chrome", response.json()["error"])
        self.assertEqual((profile / "sentinel.txt").read_text(encoding="utf-8"), "keep")


if __name__ == "__main__":
    unittest.main()

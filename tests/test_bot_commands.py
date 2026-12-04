"""Offline command status verifies actual files and counts all eight expected slots."""
from PIL import Image
import shutil

from src.config import Config
from src.models import ProductData
from src.pipeline import compute_input_digest, compute_source_digest
from src.prompts import build_bundle
from src.bot_commands import cmd_status, cmd_clean
from src.prompt_gallery import SLOT_IDS
from src.utils import PROJECT_ROOT, image_fingerprint, read_json, sha256_file, write_json


def make_cfg(tmp_path):
    template = tmp_path / "studio.yaml"
    shutil.copy2(PROJECT_ROOT / "prompts" / "aiie_studio.yaml", template)
    return Config({"amazon": {"domain": "amazon.in"}, "output": {"root": str(tmp_path)}, "watermark": {"enabled": False},
                   "gallery": {"enabled": False},
                   "studio": {"panel_width": 750, "panel_height": 1000, "templates": str(template)}})


def make_slot(adir, sid, color):
    path = adir / "generated" / f"{sid}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (750, 1000), color).save(path)
    return {"status": "ok", "file": f"generated/{sid}.png", "attempts": 1,
            "file_sha256": sha256_file(path), "image_fingerprint": image_fingerprint(path)}


def write_valid_manifest(cfg, asin, slots):
    adir = cfg.asin_dir(asin)
    reference = adir / "base_images" / "01.png"
    reference.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (750, 1000), "green").save(reference)
    refs = [image_fingerprint(reference)]
    product = ProductData(asin=asin, title="Women's cotton shirt", scrape_status="ok")
    write_json(adir / "product.json", product.to_dict())
    prompts, _ = build_bundle(product, adir, cfg)
    by_id = {item["slot_id"]: item for item in prompts}
    for sid, slot in slots.items():
        slot["input_digest"] = compute_input_digest(cfg, by_id[sid], refs)
        slot["generation_digest"] = compute_input_digest(cfg, by_id[sid], refs, include_watermark=False)
    write_json(adir / "manifest.json", {"asin": asin, "slots": slots,
               "product": product.to_dict(), "source_digest": compute_source_digest(product, refs),
               "stages": {"scrape": {"status": "ok"}}})


def test_cmd_status_returns_eight_slot_summary(tmp_path):
    cfg = make_cfg(tmp_path)
    adir = cfg.asin_dir("B0BOT00001")
    slots = {SLOT_IDS[0]: make_slot(adir, SLOT_IDS[0], "red"),
             SLOT_IDS[1]: make_slot(adir, SLOT_IDS[1], "blue"),
             SLOT_IDS[2]: {"status": "failed", "error": "timeout", "attempts": 3}}
    write_valid_manifest(cfg, "B0BOT00001", slots)
    result = cmd_status("B0BOT00001", cfg)
    assert result["slots_done"] == "2/8"
    assert result["slots_total"] == 8
    assert result["status"] == "partial"
    assert result["slots_failed"] == 1
    assert result["slots_missing"] == 5
    assert result["review_pending"] == 2


def test_cmd_status_does_not_equate_generation_with_approval(tmp_path):
    cfg = make_cfg(tmp_path)
    adir = cfg.asin_dir("B0BOT00001")
    slots = {sid: make_slot(adir, sid, (index * 25, 0, 0)) for index, sid in enumerate(SLOT_IDS)}
    write_valid_manifest(cfg, "B0BOT00001", slots)
    assert cmd_status("B0BOT00001", cfg)["status"] == "needs_review"
    for slot in slots.values():
        slot["review"] = {"status": "approved", "file_sha256": slot["file_sha256"]}
    write_valid_manifest(cfg, "B0BOT00001", slots)
    assert cmd_status("B0BOT00001", cfg)["status"] == "approved"
    (adir / slots[SLOT_IDS[0]]["file"]).write_bytes(b"corrupt")
    result = cmd_status("B0BOT00001", cfg)
    assert result["status"] == "partial"
    assert result["slots_ok"] == 7
    assert result["review_approved"] == 7


def test_cmd_status_missing_manifest(tmp_path):
    result = cmd_status("B0NOPE0001", make_cfg(tmp_path))
    assert result["status"] == "not_found"
    assert result["slots_done"] == "0/8"


def test_cmd_clean_disabled_watermark_reports_failure(tmp_path):
    result = cmd_clean("B0CLEAN001", make_cfg(tmp_path))
    assert result["failed"] == 1
    assert "disabled" in result["error"]


def test_status_rechecks_source_prompt_template_and_settings_without_writes(tmp_path):
    cfg = make_cfg(tmp_path)
    adir = cfg.asin_dir("B0BOT00001")
    slot = make_slot(adir, SLOT_IDS[0], "red")
    write_valid_manifest(cfg, "B0BOT00001", {SLOT_IDS[0]: slot})
    slot["review"] = {"status": "approved", "file_sha256": slot["file_sha256"]}
    write_valid_manifest(cfg, "B0BOT00001", {SLOT_IDS[0]: slot})
    assert cmd_status("B0BOT00001", cfg)["review_approved"] == 1
    original_manifest = (adir / "manifest.json").read_bytes()
    mutations = [(adir / "product.json", lambda: write_json(adir / "product.json", {
                     **read_json(adir / "product.json"), "title": "Changed product"})),
                 (adir / "base_images" / "01.png", lambda: Image.new("RGB", (750, 1000), "yellow").save(adir / "base_images" / "01.png")),
                 (adir / "prompts" / "prompts.json", lambda: write_json(adir / "prompts" / "prompts.json", {
                     "asin": "B0BOT00001", "slots": [{"slot_id": SLOT_IDS[0], "prompt": "Changed prompt"}]})),
                 (cfg.resolve(cfg.get("studio.templates")), lambda: cfg.resolve(cfg.get("studio.templates")).write_text("changed template"))]
    for path, mutate in mutations:
        before = path.read_bytes()
        mutate()
        result = cmd_status("B0BOT00001", cfg)
        assert result["slots_ok"] == 0
        assert result["review_approved"] == 0
        assert result["slots"][SLOT_IDS[0]]["status"] == "stale"
        assert (adir / "manifest.json").read_bytes() == original_manifest
        path.write_bytes(before)
        assert cmd_status("B0BOT00001", cfg)["slots_ok"] == 1
    cfg.data["studio"]["model_policy"] = "preserve_reference"
    assert cmd_status("B0BOT00001", cfg)["slots"][SLOT_IDS[0]]["status"] == "stale"

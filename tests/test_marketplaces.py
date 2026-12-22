"""Offline marketplace profiles, exact output and isolated source lineage."""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from src.marketplaces import (category_for, profile_for, active_ids, export_jpeg,
                              scoped_market_config, profile_digest)
from src.models import ProductData
from src.pipeline import Pipeline, compute_input_digest, compute_source_digest
from src.prompts import build_bundle
from src.provenance import current_proof
from src.utils import image_fingerprint, read_json, write_json, verify_generated_image

ASIN = "B012345678"


def source(cfg, title="Women's embroidered kurta", category="Clothing & Accessories > Kurtas"):
    product = ProductData(asin=ASIN, title=title, category=category, scrape_status="ok")
    directory = cfg.source_asin_dir(ASIN)
    references = directory / "base_images"
    references.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (600, 800), "red").save(references / "01.png")
    write_json(directory / "product.json", product.to_dict())
    return product


@pytest.mark.parametrize("market,dimensions,ratio", [
    ("amazon", (2000, 2400), "5:6"), ("myntra", (2250, 3000), "3:4"),
    ("flipkart", (1800, 2400), "3:4"), ("ajio", (1600, 2000), "4:5"),
])
def test_scraped_fashion_profile(pipeline_config, market, dimensions, ratio):
    product = source(pipeline_config)
    profile = profile_for(product, market)
    assert profile["category"] == "apparel"
    assert (profile["width"], profile["height"]) == dimensions
    assert profile["ratio"] == ratio
    assert any(s["title"] == "Fabric & craft detail" and s["recommended"] for s in profile["slots"])
    assert len(profile["slots"]) == 30
    scoped = scoped_market_config(pipeline_config, ASIN, market)
    assert scoped.asin_dir(ASIN) == pipeline_config.asin_dir(ASIN) / "marketplaces" / market
    assert scoped.source_asin_dir(ASIN) == pipeline_config.asin_dir(ASIN)
    bundle, _ = build_bundle(product, scoped.asin_dir(ASIN), scoped)
    assert [slot["slot_id"] for slot in bundle] == active_ids(scoped)
    assert all(not slot["allowed_text"] and f"{dimensions[0]}x{dimensions[1]}" in slot["prompt"] for slot in bundle)
    assert all(profile["background"] in slot["prompt"] for slot in bundle if slot["slot_id"] != "shot_white")


def test_category_specific_slots_and_unknown_fallback(pipeline_config):
    footwear = source(pipeline_config, "Men's running shoes", "Clothing & Accessories")
    assert category_for(footwear) == "footwear"
    assert {"Top view", "Bottom / sole view"} <= {s["title"] for s in profile_for(footwear, "flipkart")["slots"]}
    assert profile_for(footwear, "amazon")["ratio"] == "5:6"
    kid = ProductData(asin=ASIN, title="Baby kurta", category="Kurtas")
    assert not profile_for(kid, "amazon")["modelRequired"]
    assert "unclassified" in profile_for(ProductData(asin=ASIN), "myntra")["categoryLabel"]
    assert profile_digest(profile_for(footwear, "amazon")) != profile_digest(profile_for(footwear, "ajio"))


def test_dry_run_reuses_marketplace_bundle_and_source_lineage(pipeline_config):
    product = source(pipeline_config)
    cfg = scoped_market_config(pipeline_config, ASIN, "myntra")
    pipe = Pipeline(cfg, dry_run=True)
    assert pipe.generate([ASIN], only_slots=[active_ids(cfg)[0]])["ok"] == 1
    path = cfg.asin_dir(ASIN) / "prompts" / "prompts.json"
    first = path.read_bytes()
    assert pipe.generate([ASIN], only_slots=[active_ids(cfg)[1]])["ok"] == 1
    assert path.read_bytes() == first
    refs = [image_fingerprint(p) for p in (cfg.source_asin_dir(ASIN) / "base_images").iterdir()]
    manifest = {"source_digest": compute_source_digest(product, refs)}
    current, digests = current_proof(cfg, ASIN, manifest)
    assert current and set(digests) == set(active_ids(cfg))
    doc = read_json(path)
    for item in doc["slots"]:
        assert digests[item["slot_id"]] == compute_input_digest(cfg, item, refs)
    product.title = "Changed product"
    write_json(cfg.source_asin_dir(ASIN) / "product.json", product.to_dict())
    assert current_proof(cfg, ASIN, manifest) == (False, {})
    assert not (pipeline_config.asin_dir(ASIN) / "prompts").exists()


def test_square_verification_and_jpeg_export(pipeline_config, tmp_path: Path):
    source(pipeline_config, "Cookware", "Home & Kitchen")
    from src.catalog_rules import effective_rules
    rules = effective_rules()
    rules["sizes"]["amazon"] = {"standard": [1000, 1000], "highQuality": [1500, 1500], "highRes": [2000, 2000], "whiteMain": True, "defaultTier": "highRes", "maxImages": 9}
    pipeline_config.data["catalog"] = {"rules": rules}
    cfg = scoped_market_config(pipeline_config, ASIN, "amazon")
    profile = cfg.get("studio.marketplace_profile")
    path = tmp_path / "square.png"
    Image.new("RGB", (2000, 2000), "blue").save(path)
    assert verify_generated_image(path, targets=[1], expected_size=(2000, 2000))["ok"]
    assert not verify_generated_image(path, targets=[0.75])["ok"]
    with Image.open(io.BytesIO(export_jpeg(path, profile))) as image:
        assert image.size == (2000, 2000) and image.format == "JPEG"
        assert image.info["dpi"] == (72, 72)
    assert path.suffix == ".png"

def test_dynamic_exact_category_override_and_custom_shot(pipeline_config):
    from src.catalog_rules import effective_rules
    product = source(pipeline_config)
    rules = effective_rules()
    sizes = dict(rules["sizes"]["amazon"], defaultTier="standard")
    rules["categorySizes"][product.category] = {"amazon": sizes}
    rules["shots"].append({"id": "shot_custom", "title": "Custom detail", "instruction": "Show documented stitching.", "model": False, "categories": [product.category]})
    pipeline_config.data["catalog"] = {"rules": rules}
    cfg = scoped_market_config(pipeline_config, ASIN, "amazon")
    profile = cfg.get("studio.marketplace_profile")
    assert (profile["width"], profile["height"]) == (1600, 1920)
    assert profile["sizeSource"] == "category override"
    assert "shot_custom" in active_ids(cfg)
    bundle, _ = build_bundle(product, cfg.asin_dir(ASIN), cfg)
    item = next(s for s in bundle if s["slot_id"] == "shot_custom")
    assert "Show documented stitching." in item["prompt"]
    assert "1600x1920" in item["prompt"]


def test_invalid_mismatched_tiers_rejected():
    from src.catalog_rules import SizeRule
    with pytest.raises(ValueError):
        SizeRule(standard=(1080, 1440), highQuality=(1500, 2000), highRes=(2000, 2000))

def test_per_job_quality_tier_changes_profile_digest(pipeline_config):
    product = source(pipeline_config)
    standard = scoped_market_config(pipeline_config, ASIN, "amazon", "standard")
    high = scoped_market_config(pipeline_config, ASIN, "amazon", "highRes")
    assert standard.get("studio.panel_width") == 1600
    assert high.get("studio.panel_width") == 2000
    assert profile_digest(standard.get("studio.marketplace_profile")) != profile_digest(high.get("studio.marketplace_profile"))
    assert profile_for(product, "amazon", standard, "standard") == standard.get("studio.marketplace_profile")


def test_shared_master_selected_planning_reuse_and_examples(pipeline_config, monkeypatch):
    import base64
    from src import shot_examples
    from src.marketplaces import scoped_master_config, master_profile
    from src.planning import build_plan_request
    from src.casting import local_casting
    from src.product_brief import product_brief
    product = source(pipeline_config)
    pipeline_config.data["catalog"] = {"rules": {"masterSize": [1000, 1250]}}
    cfg = scoped_master_config(pipeline_config, ASIN)
    pipe = Pipeline(cfg, dry_run=True)
    requested = []

    def plan(asin, product, refs, notes, **kwargs):
        requested.append(kwargs["selected_ids"])
        return None

    monkeypatch.setattr(pipe, "_ensure_plan", plan)
    assert pipe.generate([ASIN], only_slots=["shot_mid"])["ok"] == 1
    path = cfg.asin_dir(ASIN) / "prompts/prompts.json"
    initial = read_json(path)
    assert [item["slot_id"] for item in initial["slots"]] == ["shot_mid"]
    assert pipe.generate([ASIN], only_slots=["shot_mid"])["ok"] == 1
    assert requested == [["shot_mid"]]
    assert pipe.generate([ASIN], only_slots=["shot_mid", "shot_back"])["ok"] == 1
    assert requested[-1] == ["shot_back"]
    saved = read_json(path)
    assert len(saved["slots"]) == 2
    assert saved["slots"][0] == initial["slots"][0]
    original = cfg.get("studio.marketplace_profile")
    pipeline_config.data["catalog"]["rules"]["sizes"] = {"amazon": {
        "standard": [1000, 1000], "highQuality": [1500, 1500], "highRes": [2000, 2000],
        "defaultTier": "highRes", "whiteMain": True, "maxImages": 9}}
    assert master_profile(product, pipeline_config) == original
    casting = local_casting(product, cfg)
    request = build_plan_request(product, casting, product_brief(product, casting, cfg),
                                 cfg, selected_ids=["shot_mid"])
    assert "exactly 1 panels" in request
    assert '"id": "shot_mid"' in request and '"id": "shot_back"' not in request
    buf = io.BytesIO()
    Image.new("RGB", (300, 400), "green").save(buf, "PNG")
    encoded = base64.b64encode(buf.getvalue()).decode()
    shot_examples.upload(pipeline_config, ASIN, "shot_back", encoded)
    assert shot_examples.paths(pipeline_config, ASIN, "shot_back")
    assert not shot_examples.paths(pipeline_config, ASIN, "shot_mid")
    manifest = pipe.load_manifest(ASIN)
    manifest["source_digest"] = compute_source_digest(product, [image_fingerprint(p) for p in (cfg.source_asin_dir(ASIN) / "base_images").iterdir()])
    assert set(current_proof(cfg, ASIN, manifest)[1]) == {"shot_mid"}
    assert pipe.generate([ASIN], only_slots=["shot_back"])["ok"] == 1
    assert requested[-1] == ["shot_back"]
    updated = read_json(path)
    assert "COMPOSITION EXAMPLES" in next(s["prompt"] for s in updated["slots"] if s["slot_id"] == "shot_back")
    refs = list((cfg.source_asin_dir(ASIN) / "base_images").iterdir())
    attached = pipe._shot_refs(ASIN, "shot_back", refs, [], product, None)
    assert attached[-1] == shot_examples.paths(cfg, ASIN, "shot_back")[0]
    assert pipe._shot_refs(ASIN, "shot_mid", refs, [], product, None) == refs
    with pytest.raises(ValueError):
        shot_examples.upload(cfg, ASIN, "shot_mid", "not-base64!")


def test_shared_master_exports_multiple_dimensions_without_mutation(pipeline_config, tmp_path):
    from src.marketplaces import scoped_master_config
    product = source(pipeline_config)
    cfg = scoped_master_config(pipeline_config, ASIN)
    path = tmp_path / "master.png"
    Image.new("RGB", (2250, 3000), "red").save(path)
    before = path.read_bytes()
    for market in ("amazon", "flipkart"):
        for tier in ("standard", "highRes"):
            target = profile_for(product, market, cfg, tier)
            with Image.open(io.BytesIO(export_jpeg(path, target, shared=True))) as rendered:
                assert rendered.size == (target["width"], target["height"])
                assert rendered.format == "JPEG"
    assert path.read_bytes() == before


def test_shared_master_reuses_completed_pixels_across_export_settings(pipeline_config, monkeypatch):
    from src.marketplaces import scoped_master_config
    source(pipeline_config, "Cooking pan", "Home & Kitchen")
    pipeline_config.data["catalog"] = {"rules": {"masterSize": [1000, 1250]}}
    pipeline_config.data["studio"]["ai_planning"] = False
    calls = []

    class Driver:
        def __init__(self, cfg, **kwargs):
            self.cfg = cfg
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def begin_batch(self, reference_images):
            pass
        restart_batch = begin_batch
        def set_completed_images(self, paths):
            pass
        def generate_image(self, prompt, reference_images, dest, **kwargs):
            calls.append(dest.name)
            Image.new("RGB", (1000, 1250), "blue").save(dest, "PNG")
            return {"ok": True, "path": str(dest)}

    monkeypatch.setattr("src.gemini_web.GeminiWeb", Driver)
    cfg = scoped_master_config(pipeline_config, ASIN)
    assert Pipeline(cfg).generate([ASIN], only_slots=["shot_white"])["slots_ok"] == 1
    path = cfg.asin_dir(ASIN) / "generated/shot_white.png"
    before = path.read_bytes()
    # Changing export tier or dimensions does not change the master contract.
    pipeline_config.data["catalog"]["rules"]["sizes"] = {"amazon": {
        "standard": [1000, 1000], "highQuality": [1500, 1500], "highRes": [2000, 2000],
        "defaultTier": "standard", "whiteMain": True, "maxImages": 9}}
    next_cfg = scoped_master_config(pipeline_config, ASIN)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *a, **k: pytest.fail("Opened provider for cached master"))
    assert Pipeline(next_cfg).generate([ASIN], only_slots=["shot_white"])["slots_ok"] == 1
    assert calls == ["shot_white.png"]
    assert path.read_bytes() == before

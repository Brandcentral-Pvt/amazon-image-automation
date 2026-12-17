"""Pipeline regressions use real images and the public orchestration path."""
import hashlib

from PIL import Image
import pytest

from src.models import ProductData
from src.pipeline import Pipeline, PipelineCancelled
from src.prompt_gallery import SLOT_IDS
from src.utils import read_json, write_json

ASIN = "B0TEST0001"


def seed(cfg, asin=ASIN):
    product = ProductData(asin=asin, title="Steel water bottle", category="Kitchen", scrape_status="ok")
    directory = cfg.asin_dir(asin)
    write_json(directory / "product.json", product.to_dict())
    (directory / "base_images").mkdir()
    Image.new("RGB", (600, 800), "black").save(directory / "base_images/01.jpg")
    return product


class Generator:
    def __init__(self, cfg, **kwargs):
        self.cfg = cfg
        self.calls = []
        self.batches = []
        self.baselines = []
        self.error = None
        self.duplicate = False
        self.fail_slots = set()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def begin_batch(self, reference_images):
        self.batches.append(reference_images)

    restart_batch = begin_batch

    def set_completed_images(self, paths):
        self.baselines.append(list(paths))

    def generate_image(self, prompt, reference_images, dest, **kwargs):
        self.calls.append(dest.name)
        if dest.stem in self.fail_slots:
            raise RuntimeError(f"forced failure for {dest.name}")
        if self.error:
            raise self.error
        color = (100, 150, 200) if self.duplicate else tuple(hashlib.sha256(prompt.encode()).digest()[:3])
        Image.new("RGB", (self.cfg.get("studio.panel_width"), self.cfg.get("studio.panel_height")), color).save(dest, "PNG")
        return {"ok": True, "path": str(dest)}


@pytest.fixture
def generation(pipeline_config, monkeypatch):
    seed(pipeline_config)
    driver = Generator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    return Pipeline(pipeline_config), driver


def test_real_outputs_and_complete_resume_never_open_browser(generation, monkeypatch):
    pipeline, driver = generation
    assert pipeline.generate([ASIN]) == {"ok": 1, "failed": 0, "slots_ok": 8, "slots_failed": 0}
    manifest = pipeline.load_manifest(ASIN)
    assert len(driver.calls) == 8
    assert all(s["file_sha256"] and s["image_fingerprint"] and s["review_status"] == "pending"
               for s in manifest["slots"].values())
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: pytest.fail("Opened cached browser"))
    assert pipeline.generate([ASIN])["slots_ok"] == 8


def test_missing_input_is_counted_alongside_success(generation):
    pipeline, _ = generation
    result = pipeline.generate([ASIN, "B0MISSING1"])
    assert result == {"ok": 1, "failed": 1, "slots_ok": 8, "slots_failed": 8}
    assert pipeline.load_manifest("B0MISSING1")["status"] == "failed"


def test_missing_references_never_open_browser(generation, monkeypatch):
    pipeline, driver = generation
    (pipeline.asin_dir(ASIN) / "base_images/01.jpg").unlink()
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: pytest.fail("Opened without references"))
    assert pipeline.generate([ASIN])["failed"] == 1
    assert driver.calls == []


def test_corrupt_reference_is_failure(generation):
    pipeline, driver = generation
    (pipeline.asin_dir(ASIN) / "base_images/01.jpg").write_bytes(b"broken")
    assert pipeline.generate([ASIN])["failed"] == 1
    assert not driver.calls


def test_only_requested_slot_is_generated(generation):
    pipeline, driver = generation
    result = pipeline.generate([ASIN], only_slots=[SLOT_IDS[4]])
    assert result["slots_ok"] == 1 and len(driver.calls) == 1
    assert driver.calls[0] == SLOT_IDS[4] + ".png"
    assert pipeline.load_manifest(ASIN)["status"] == "partial"


def test_bad_selection_rejected_before_work(generation):
    pipeline, _ = generation
    for selected in ([], ["../../outside"], ["09_unknown"]):
        with pytest.raises(ValueError):
            pipeline.generate([ASIN], only_slots=selected)


def test_force_selective_regeneration_invalidates_only_replaced_review(generation):
    pipeline, driver = generation
    pipeline.generate([ASIN])
    manifest = pipeline.load_manifest(ASIN)
    for slot in manifest["slots"].values():
        slot.update(review_status="approved", review={"status": "approved", "file_sha256": slot["file_sha256"]})
    pipeline.save_manifest(ASIN, manifest)
    pipeline.force = True
    pipeline.generate([ASIN], only_slots=[SLOT_IDS[3]])
    after = pipeline.load_manifest(ASIN)
    assert len(driver.calls) == 9
    assert after["slots"][SLOT_IDS[3]]["review_status"] == "pending"
    assert "review" not in after["slots"][SLOT_IDS[3]]
    assert after["slots"][SLOT_IDS[0]]["review_status"] == "approved"


def test_corrupt_cached_output_regenerates_it(generation):
    pipeline, driver = generation
    pipeline.generate([ASIN])
    (pipeline.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[2]}.png").write_bytes(b"not an image")
    assert pipeline.generate([ASIN])["slots_ok"] == 8
    assert len(driver.calls) == 9
    assert len(driver.batches[-1]) == 2  # source plus an accepted identity anchor


def test_modified_valid_cached_output_regenerates_it(generation):
    pipeline, driver = generation
    pipeline.generate([ASIN])
    Image.new("RGB", (750, 1000), "pink").save(pipeline.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[2]}.png")
    pipeline.generate([ASIN])
    assert len(driver.calls) == 9


@pytest.mark.parametrize("change", ["reference", "title"])
def test_input_change_invalidates_all_stale_slots(generation, change):
    pipeline, driver = generation
    pipeline.generate([ASIN])
    kwargs = {}
    if change == "reference":
        Image.new("RGB", (600, 800), "orange").save(pipeline.asin_dir(ASIN) / "base_images/01.jpg")
    else:
        path = pipeline.asin_dir(ASIN) / "product.json"
        data = read_json(path)
        data["title"] = "A different steel water bottle"
        write_json(path, data)
    pipeline.generate([ASIN], only_slots=[SLOT_IDS[0]], **kwargs)
    after = pipeline.load_manifest(ASIN)
    assert len(driver.calls) == 9
    assert after["slots"][SLOT_IDS[0]]["status"] == "ok"
    assert all(after["slots"][sid]["status"] == "stale" for sid in SLOT_IDS[1:])
    assert after["status"] == "partial"


def test_duplicates_are_failed_even_if_driver_returns_ok(generation):
    pipeline, driver = generation
    driver.duplicate = True
    result = pipeline.generate([ASIN])
    assert result["slots_ok"] == 1 and result["slots_failed"] == 7
    assert result["failed"] == 1


def test_failed_watermark_is_not_a_completed_slot(generation, monkeypatch):
    pipeline, _ = generation
    pipeline.cfg.data["watermark"] = {"enabled": True, "engine_dir": "/missing"}
    monkeypatch.setattr("src.pipeline.clean_generated_image", lambda *args: {"status": "skipped", "detail": "model missing"})
    result = pipeline.generate([ASIN], only_slots=[SLOT_IDS[0]])
    assert result["slots_ok"] == 0 and result["slots_failed"] == 1
    assert pipeline.load_manifest(ASIN)["slots"][SLOT_IDS[0]]["status"] == "failed"


def test_ambiguous_submission_stops_entire_batch_without_retry(generation):
    pipeline, driver = generation
    class Ambiguous(RuntimeError):
        unsafe_to_retry = True
    driver.error = Ambiguous("Could have been submitted")
    pipeline.cfg.data["gemini"]["slot_retries"] = 2
    result = pipeline.generate([ASIN])
    assert result["slots_failed"] == 8
    assert len(driver.calls) == 1
    assert pipeline.load_manifest(ASIN)["slots"][SLOT_IDS[0]]["attempts"] == 1


def test_plan_limit_stops_the_batch_and_every_slot_names_the_reason(generation):
    pipeline, driver = generation
    class LimitReached(RuntimeError):
        stops_batch = True
    driver.error = LimitReached("ChatGPT is not accepting uploads on this account")
    pipeline.cfg.data["gemini"]["slot_retries"] = 2
    result = pipeline.generate([ASIN])
    assert result["slots_failed"] == 8
    # No retry of the first slot and no attempt at the other seven.
    assert len(driver.calls) == 1
    slots = pipeline.load_manifest(ASIN)["slots"]
    assert "not accepting uploads" in slots[SLOT_IDS[0]]["error"]
    for slot_id in SLOT_IDS[1:]:
        assert slots[slot_id]["error"].startswith("Batch stopped: ChatGPT is not accepting uploads")


def test_checkpoint_cancellation_propagates(generation):
    pipeline, driver = generation
    def cancel():
        raise PipelineCancelled("User cancelled")
    pipeline.check_control = cancel
    with pytest.raises(PipelineCancelled):
        pipeline.generate([ASIN])
    assert not driver.calls


def test_control_and_progress_events_use_real_slot_outcomes(generation):
    pipeline, _ = generation
    events = []
    pipeline.on_event = events.append
    pipeline.generate([ASIN], only_slots=SLOT_IDS[:2])
    assert events[0]["type"] == "plan" and events[0]["slots_total"] == 2
    completions = [event for event in events if event["type"] == "slot_complete"]
    assert [event["slot_id"] for event in completions] == SLOT_IDS[:2]
    assert all(event["status"] == "ok" for event in completions)


def test_failed_source_refresh_cannot_reuse_old_references(generation, monkeypatch):
    pipeline, driver = generation
    product = ProductData.from_dict(read_json(pipeline.asin_dir(ASIN) / "product.json"))
    monkeypatch.setattr("src.scraper.scrape_many", lambda *args: {ASIN: product})
    monkeypatch.setattr("src.pipeline.download_base_images", lambda *args: [])
    result = pipeline.run([ASIN])
    assert result["failed"] == 1
    assert not driver.calls
    assert read_json(pipeline.asin_dir(ASIN) / "product.json")["scrape_status"] == "failed"


def test_dry_run_counts_missing_inputs_and_never_generates(generation):
    pipeline, driver = generation
    pipeline.dry_run = True
    result = pipeline.generate([ASIN, "B0MISSING1"])
    assert result["ok"] == 1 and result["failed"] == 1 and result["dry_run"]
    assert not driver.calls


def test_escaping_manifest_path_is_never_reused(generation):
    pipeline, driver = generation
    pipeline.generate([ASIN])
    data = pipeline.load_manifest(ASIN)
    data["slots"][SLOT_IDS[0]]["file"] = "../../somewhere.png"
    pipeline.save_manifest(ASIN, data)
    pipeline.generate([ASIN])
    assert len(driver.calls) == 9


def test_fresh_per_slot_chats_receive_established_identity_anchor(generation):
    pipeline, driver = generation
    pipeline.cfg.data["gemini"]["new_chat_per_slot"] = True
    product_path = pipeline.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton shirt"
    product["category"] = "Clothing"
    write_json(product_path, product)
    result = pipeline.generate([ASIN], only_slots=SLOT_IDS[:3])
    assert result["slots_ok"] == 3
    hero = pipeline.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[0]}.png"
    assert len(driver.batches) == 3
    assert hero in driver.batches[1] and hero in driver.batches[2]
    assert all(batch[0].parent.name == "base_images" for batch in driver.batches)


def test_insufficient_attachment_limit_fails_without_identity_drift(generation):
    pipeline, driver = generation
    pipeline.cfg.data["gemini"].update(new_chat_per_slot=True, max_reference_images=1)
    product_path = pipeline.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton shirt"
    write_json(product_path, product)
    result = pipeline.generate([ASIN], only_slots=SLOT_IDS[:2])
    assert result["slots_ok"] == 1 and result["slots_failed"] == 1
    assert len(driver.calls) == 1


def test_generation_proof_separates_optional_cleanup_from_product_contract(generation):
    from src.pipeline import compute_input_digest
    pipeline, _ = generation
    pipeline.generate([ASIN], only_slots=[SLOT_IDS[0]])
    slot = pipeline.load_manifest(ASIN)["slots"][SLOT_IDS[0]]
    assert slot["generation_digest"] and slot["generation_digest"] != slot["input_digest"]
    item = {"prompt": "fixed product brief"}
    refs = ["reference-pixel-hash"]
    old_full = compute_input_digest(pipeline.cfg, item, refs)
    old_generation = compute_input_digest(pipeline.cfg, item, refs, include_watermark=False)
    pipeline.cfg.data["watermark"] = {"enabled": True, "engine_dir": "/engine"}
    assert compute_input_digest(pipeline.cfg, item, refs) != old_full
    assert compute_input_digest(pipeline.cfg, item, refs, include_watermark=False) == old_generation
    pipeline.cfg.data["studio"]["model_policy"] = "preserve_reference"
    assert compute_input_digest(pipeline.cfg, item, refs, include_watermark=False) != old_generation


def test_materialized_defaults_do_not_invalidate_unchanged_outputs(pipeline_config):
    from src.pipeline import compute_input_digest
    item = {"prompt": "same verified product prompt"}
    before = compute_input_digest(pipeline_config, item, ["same-reference"])
    pipeline_config.data["studio"].update(model_policy="fresh", background_policy="consistent")
    pipeline_config.data["casting"] = {"overrides": {}}
    pipeline_config.data["gallery"]["exclude_categories"] = ["SYSTEM TASK CODE"]
    pipeline_config.data["watermark"].update(engine_dir="", python="", model="", device="cpu", threads=0, timeout_sec=180)
    pipeline_config.data["gemini"]["image_check"].update(enabled=True, aspect_tolerance=0.03,
        reject_reference_echo=True, reject_duplicate_panel=True)
    assert compute_input_digest(pipeline_config, item, ["same-reference"]) == before


class ParallelGenerator(Generator):
    def __init__(self, cfg, **kwargs):
        super().__init__(cfg, **kwargs)
        self.parallel_batches = []
        self.cancel_after_start = False

    def generate_parallel(self, tasks, *, parallel_tabs=None, on_slot_start=None,
                          on_slot_success=None, on_slot_error=None, check_control=None, get_refs=None):
        self.parallel_batches.append((parallel_tabs, [t["slot_id"] for t in tasks],
                                      [list(t["reference_images"]) for t in tasks]))
        for task in tasks:
            if check_control:
                check_control()
            sid = task["slot_id"]
            if on_slot_start:
                on_slot_start(sid)
            if self.cancel_after_start:
                raise PipelineCancelled("Cancelled")
            refs = get_refs() if get_refs else task["reference_images"]
            try:
                result = self.generate_image(task["prompt"], refs, task["dest"])
            except Exception as exc:
                if on_slot_error:
                    on_slot_error(sid, exc, 1)
                continue
            if on_slot_success:
                on_slot_success(sid, result)
        return {"ok": len(tasks), "failed": 0}


def test_parallel_pipeline_runs_all_8_slots_and_updates_manifest(pipeline_config, monkeypatch):
    seed(pipeline_config)
    driver = ParallelGenerator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    result = Pipeline(pipeline_config).generate([ASIN])
    assert result == {"ok": 1, "failed": 0, "slots_ok": 8, "slots_failed": 0}
    assert len(driver.parallel_batches) == 2
    assert driver.parallel_batches[0][:2] == (1, [SLOT_IDS[0]])
    assert driver.parallel_batches[1][1] == SLOT_IDS[1:]
    hero = pipeline_config.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[0]}.png"
    assert all(hero in refs for refs in driver.parallel_batches[1][2])


def test_parallel_anchor_first_generates_hero_then_remaining_7_with_anchor(pipeline_config, monkeypatch):
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton kurta"
    product["category"] = "Clothing"
    write_json(product_path, product)
    pipeline_config.data["gemini"]["parallel_anchor_first"] = True
    driver = ParallelGenerator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    result = Pipeline(pipeline_config).generate([ASIN])
    assert result == {"ok": 1, "failed": 0, "slots_ok": 8, "slots_failed": 0}
    assert len(driver.parallel_batches) == 2
    assert driver.parallel_batches[0][1] == [SLOT_IDS[0]]
    assert driver.parallel_batches[1][1] == SLOT_IDS[1:]
    hero = pipeline_config.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[0]}.png"
    assert all(hero in refs for refs in driver.parallel_batches[1][2])


def test_model_anchor_first_is_default_for_parallel_apparel(pipeline_config, monkeypatch):
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton kurta"
    product["category"] = "Clothing"
    write_json(product_path, product)
    driver = ParallelGenerator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    assert Pipeline(pipeline_config).generate([ASIN])["slots_ok"] == 8
    assert len(driver.parallel_batches) == 2
    assert driver.parallel_batches[0][1] == [SLOT_IDS[0]]
    hero = pipeline_config.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[0]}.png"
    assert all(hero in refs for refs in driver.parallel_batches[1][2])
    manifest = Pipeline(pipeline_config).load_manifest(ASIN)
    assert manifest["model_anchor"]["slot_id"] == SLOT_IDS[0]


def test_sequential_apparel_establishes_model_before_remaining_slots(pipeline_config, monkeypatch):
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton kurta"
    product["category"] = "Clothing"
    write_json(product_path, product)
    driver = Generator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    pipeline = Pipeline(pipeline_config)
    assert pipeline.generate([ASIN])["slots_ok"] == 8
    assert driver.calls[0] == f"{SLOT_IDS[0]}.png"
    hero = pipeline_config.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[0]}.png"
    assert any(hero in batch for batch in driver.batches)
    manifest = pipeline.load_manifest(ASIN)
    assert manifest["model_anchor"]["slot_id"] == SLOT_IDS[0]


def test_sequential_apparel_skips_model_panels_when_anchor_fails(pipeline_config, monkeypatch):
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton kurta"
    product["category"] = "Clothing"
    write_json(product_path, product)
    driver = Generator(pipeline_config)
    driver.fail_slots = {SLOT_IDS[0]}
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    pipeline = Pipeline(pipeline_config)
    result = pipeline.generate([ASIN])
    manifest = pipeline.load_manifest(ASIN)
    for sid in (SLOT_IDS[0], SLOT_IDS[2], SLOT_IDS[4], SLOT_IDS[5]):
        assert manifest["slots"][sid]["status"] == "failed"
    for sid in (SLOT_IDS[1], SLOT_IDS[3], SLOT_IDS[6], SLOT_IDS[7]):
        assert manifest["slots"][sid]["status"] == "ok"
    assert result["slots_ok"] == 4 and result["slots_failed"] == 4
    assert manifest["slots"][SLOT_IDS[2]]["attempts"] == 0
    assert len(driver.calls) == 5


def test_parallel_apparel_skips_model_panels_when_anchor_fails(pipeline_config, monkeypatch):
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton kurta"
    product["category"] = "Clothing"
    write_json(product_path, product)
    driver = ParallelGenerator(pipeline_config)
    driver.fail_slots = {SLOT_IDS[0]}
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    pipeline = Pipeline(pipeline_config)
    result = pipeline.generate([ASIN])
    assert driver.parallel_batches[0][1] == [SLOT_IDS[0]]
    assert driver.parallel_batches[1][1] == [SLOT_IDS[1], SLOT_IDS[3], SLOT_IDS[6], SLOT_IDS[7]]
    manifest = pipeline.load_manifest(ASIN)
    for sid in (SLOT_IDS[0], SLOT_IDS[2], SLOT_IDS[4], SLOT_IDS[5]):
        assert manifest["slots"][sid]["status"] == "failed"
    assert result["slots_ok"] == 4 and result["slots_failed"] == 4


def test_partial_bundle_generates_only_missing_slots(pipeline_config, monkeypatch):
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton kurta"
    product["category"] = "Clothing"
    write_json(product_path, product)
    driver = ParallelGenerator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    pipeline = Pipeline(pipeline_config)
    assert pipeline.generate([ASIN])["slots_ok"] == 8
    missing = [SLOT_IDS[2], SLOT_IDS[4], SLOT_IDS[6]]
    for sid in missing:
        (pipeline_config.asin_dir(ASIN) / "generated" / f"{sid}.png").unlink()
    assert pipeline.generate([ASIN])["slots_ok"] == 8
    assert len(driver.calls) == 11  # the original eight plus only the three missing
    assert driver.parallel_batches[-1][1] == missing
    hero = pipeline_config.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[0]}.png"
    assert hero.exists()
    assert all(hero in refs for refs in driver.parallel_batches[-1][2])


def test_force_regenerates_all_eight_completed_slots(pipeline_config, monkeypatch):
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton kurta"
    product["category"] = "Clothing"
    write_json(product_path, product)
    driver = ParallelGenerator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    pipeline = Pipeline(pipeline_config)
    pipeline.generate([ASIN])
    pipeline.force = True
    assert pipeline.generate([ASIN])["slots_ok"] == 8
    assert len(driver.calls) == 16
    assert sorted(driver.parallel_batches[-2][1] + driver.parallel_batches[-1][1]) == sorted(SLOT_IDS)


def test_existing_complete_files_are_reused_when_manifest_is_lost(pipeline_config, monkeypatch):
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product["title"] = "Women's cotton kurta"
    product["category"] = "Clothing"
    write_json(product_path, product)
    driver = ParallelGenerator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    pipeline = Pipeline(pipeline_config)
    pipeline.generate([ASIN])
    (pipeline.asin_dir(ASIN) / "manifest.json").unlink()
    pipeline.generate([ASIN])
    assert len(driver.calls) == 8  # no second generation pass


def test_parallel_cancellation_reverts_generating_slots_to_pending(pipeline_config, monkeypatch):
    seed(pipeline_config)
    driver = ParallelGenerator(pipeline_config)
    driver.cancel_after_start = True
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    with pytest.raises(PipelineCancelled):
        Pipeline(pipeline_config).generate([ASIN])
    manifest = Pipeline(pipeline_config).load_manifest(ASIN)
    assert manifest["slots"][SLOT_IDS[0]]["status"] == "pending"


def test_parallel_provider_limit_on_hero_prevents_supporting_requests(pipeline_config, monkeypatch):
    from src.chatgpt_web import ChatGPTLimitReached
    seed(pipeline_config)
    driver = ParallelGenerator(pipeline_config)
    driver.error = ChatGPTLimitReached("account allowance reached")
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    result = Pipeline(pipeline_config).generate([ASIN])
    assert result["slots_failed"] == 8
    assert len(driver.calls) == 1
    assert len(driver.parallel_batches) == 1


def test_real_gemini_constructor_contract(pipeline_config, monkeypatch):
    """The real driver must be constructible without a browser or a fictitious user_id."""
    from src.gemini_web import GeminiWeb
    seed(pipeline_config)
    calls = []
    fake = Generator(pipeline_config)

    def enter(driver):
        calls.append(driver)
        return fake

    monkeypatch.setattr(GeminiWeb, "__enter__", enter)
    monkeypatch.setattr(GeminiWeb, "__exit__", lambda *args: None)
    pipeline_config.data["studio"]["ai_planning"] = False
    assert Pipeline(pipeline_config, user_id="legacy-label").generate([ASIN])["slots_ok"] == 8
    assert len(calls) == 1
    assert isinstance(calls[0], GeminiWeb)


def test_api_sourced_product_persists_references_and_manifest(pipeline_config, monkeypatch):
    pipeline = Pipeline(pipeline_config)
    product = ProductData(asin=ASIN, title="API product", scrape_status="ok",
                          image_urls=["https://example.invalid/ref.jpg"])
    monkeypatch.setattr("src.pipeline.fetch_products_via_api", lambda *args: {ASIN:product})
    def download(_product, directory, _cfg):
        ref = directory/"base_images"/"01.png"
        ref.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB",(750,1000),"green").save(ref)
        return [ref]
    monkeypatch.setattr("src.pipeline.download_base_images",download)
    def unexpected(*args):
        pytest.fail("Valid API product should not require browser scraping")
    monkeypatch.setattr("src.scraper.scrape_many",unexpected)
    result = pipeline.scrape([ASIN])
    assert result[ASIN].scrape_status == "ok"
    assert read_json(pipeline.asin_dir(ASIN)/"product.json")["title"] == "API product"
    manifest = read_json(pipeline.asin_dir(ASIN)/"manifest.json")
    assert manifest["stages"]["base_images"]["count"] == 1
    assert manifest["source_digest"]


def test_plan_continuation_preserves_model_and_approved_outputs(pipeline_config, monkeypatch):
    import json
    from test_planning import sample_plan, sample_panels
    seed(pipeline_config)
    product_path = pipeline_config.asin_dir(ASIN) / "product.json"
    product = read_json(product_path)
    product.update(title="Women's cotton kurta", category="Clothing")
    write_json(product_path, product)

    class PlannedGenerator(ParallelGenerator):
        supports_planning = True
        plans = 0

        def plan_prompts(self, request, reference_images):
            self.plans += 1
            return json.dumps(sample_plan(panels=sample_panels(f"Plan {self.plans}")))

    driver = PlannedGenerator(pipeline_config)
    # The real provider class advertises supports_planning, not an instance factory.
    monkeypatch.setattr("src.pipeline.get_driver", lambda cfg: driver_factory)
    def driver_factory(*args, **kwargs):
        return driver
    driver_factory.supports_planning = True
    pipe = Pipeline(pipeline_config)
    assert pipe.generate([ASIN], only_slots=[SLOT_IDS[0]], extra_notes="original")["slots_ok"] == 1
    prompts = pipeline_config.asin_dir(ASIN) / "prompts/prompts.json"
    original = prompts.read_bytes()
    manifest = pipe.load_manifest(ASIN)
    hero = manifest["slots"][SLOT_IDS[0]]
    hero.update(review_status="approved", review={"status": "approved", "file_sha256": hero["file_sha256"]})
    pipe.save_manifest(ASIN, manifest)
    assert Pipeline(pipeline_config).generate([ASIN], only_slots=SLOT_IDS[:3], extra_notes="ignore on resume")["slots_ok"] == 3
    assert driver.plans == 1 and len(driver.calls) == 3
    assert prompts.read_bytes() == original
    assert pipe.load_manifest(ASIN)["slots"][SLOT_IDS[0]]["review_status"] == "approved"
    anchor = pipeline_config.asin_dir(ASIN) / "generated" / f"{SLOT_IDS[0]}.png"
    assert all(anchor in refs for refs in driver.parallel_batches[-1][2])
    # Explicit selective replacement allows a correction, without planning
    # again or invalidating the hero's approval.
    assert Pipeline(pipeline_config, force=True).generate([ASIN], only_slots=[SLOT_IDS[1]],
                                                         extra_notes="correct sleeve")["slots_ok"] == 1
    assert driver.plans == 1
    saved = read_json(prompts)
    assert "correct sleeve" in saved["slots"][1]["prompt"]
    assert "correct sleeve" not in saved["slots"][0]["prompt"]
    assert pipe.load_manifest(ASIN)["slots"][SLOT_IDS[0]]["review_status"] == "approved"
    assert Pipeline(pipeline_config, force=True).generate([ASIN], extra_notes="new set")["slots_ok"] == 8
    assert driver.plans == 2
    assert pipe.load_manifest(ASIN)["slots"][SLOT_IDS[0]]["review_status"] == "pending"


def test_cancelled_explicit_replacement_does_not_adopt_old_file_as_new(pipeline_config, monkeypatch):
    seed(pipeline_config)
    driver = ParallelGenerator(pipeline_config)
    monkeypatch.setattr("src.gemini_web.GeminiWeb", lambda *args, **kwargs: driver)
    pipe = Pipeline(pipeline_config)
    assert pipe.generate([ASIN], only_slots=SLOT_IDS[:2])["slots_ok"] == 2
    original = pipe.load_manifest(ASIN)["slots"][SLOT_IDS[0]]["file_sha256"]
    driver.cancel_after_start = True
    with pytest.raises(PipelineCancelled):
        Pipeline(pipeline_config, force=True).generate([ASIN], only_slots=[SLOT_IDS[0]],
                                                       extra_notes="correct lighting")
    slot = pipe.load_manifest(ASIN)["slots"][SLOT_IDS[0]]
    assert slot["status"] == "pending" and slot["needs_regeneration"]
    driver.cancel_after_start = False
    assert pipe.generate([ASIN], only_slots=[SLOT_IDS[0]])["slots_ok"] == 1
    slot = pipe.load_manifest(ASIN)["slots"][SLOT_IDS[0]]
    assert slot["file_sha256"] != original
    assert "needs_regeneration" not in slot

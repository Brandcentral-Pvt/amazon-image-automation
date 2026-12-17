"""Gemini plan parsing, persistence and prompt integration, fully offline."""
import json

import pytest

from src import planning
from src.models import ProductData
from src.prompt_gallery import SLOT_IDS
from src.prompts import build_bundle, load_studio


def sample_panels(marker: str = "Planned panel") -> list[dict[str, str]]:
    return [{"slot_id": slot, "prompt": f"{marker} {slot}. " + "x" * 60}
            for slot in SLOT_IDS]


def sample_plan(**overrides) -> dict:
    plan = {
        "model_identity": {
            "presentation": "adult woman",
            "age_group": "Adult",
            "description": "A tall woman with warm brown skin, short curly black hair "
                           "and a friendly oval face.",
            "rationale": "Suits the everyday styling of this listing.",
        },
        "background_family": "a soft neutral studio with warm daylight",
        "panels": sample_panels(),
    }
    plan.update(overrides)
    return plan


def test_parse_plan_accepts_fenced_prose_and_orders_slots():
    payload = sample_panels()
    plan = sample_plan(panels=list(reversed(payload)))
    text = "Here is the plan:\n```json\n" + json.dumps(plan) + "\n```\nDone."
    parsed = planning.parse_plan_text(text, model_required=True)
    assert [panel["slot_id"] for panel in parsed["panels"]] == list(SLOT_IDS)
    assert parsed["model_identity"]["description"].startswith("A tall woman")
    assert parsed["background_family"] == "a soft neutral studio with warm daylight"


def test_parse_plan_reads_a_later_json_object_after_an_unrelated_one():
    decoy = json.dumps({"status": "thinking", "detail": "not the plan"})
    plan = json.dumps(sample_plan())
    text = f"{decoy}\nthen\n{plan}"
    parsed = planning.parse_plan_text(text, model_required=True)
    assert len(parsed["panels"]) == len(SLOT_IDS)


@pytest.mark.parametrize("mutate, expected", [
    (lambda plan: plan.pop("panels"), "panels"),
    (lambda plan: plan["panels"].pop(), "missing slots"),
    (lambda plan: plan["panels"].__setitem__(0, {"slot_id": "99_unknown", "prompt": "x" * 80}), "unknown slot"),
    (lambda plan: plan["panels"].__setitem__(0, {"slot_id": SLOT_IDS[0], "prompt": "short"}), "too short"),
    (lambda plan: plan["panels"].append(plan["panels"][0]), "repeats slot"),
])
def test_parse_plan_rejects_incomplete_or_ambiguous_slots(mutate, expected):
    plan = sample_plan()
    mutate(plan)
    with pytest.raises(ValueError, match=expected):
        planning.parse_plan_text(json.dumps(plan), model_required=True)


def test_parse_plan_rejects_model_identity_derived_from_source_photos():
    plan = sample_plan()
    plan["model_identity"]["description"] = (
        "The same person as the woman in the photo, with identical hair and face.")
    with pytest.raises(ValueError, match="derive the model"):
        planning.parse_plan_text(json.dumps(plan), model_required=True)


def test_hard_goods_plan_cannot_describe_a_model():
    plan = sample_plan(model_identity={})
    parsed = planning.parse_plan_text(json.dumps(plan), model_required=False)
    assert parsed["model_identity"] == {}


def test_model_required_plan_needs_an_identity():
    plan = sample_plan(model_identity={})
    with pytest.raises(ValueError, match="too short"):
        planning.parse_plan_text(json.dumps(plan), model_required=True)


def test_request_names_every_canonical_slot_and_keeps_source_photos_as_evidence(
        pipeline_config):
    product = ProductData(asin="B0PLAN0001", title="Women's cotton kurti",
                          category="Clothing", scrape_status="ok",
                          bullets=["Soft cotton", "Machine washable"],
                          attributes={"Colour": "Indigo"})
    slots, _ = load_studio(pipeline_config)
    from src.casting import local_casting
    from src.product_brief import product_brief
    casting = local_casting(product, pipeline_config)
    request = planning.build_plan_request(product, casting,
                                          product_brief(product, casting, pipeline_config),
                                          pipeline_config, "Use a calm interior")
    for slot in slots:
        assert slot.id in request
    assert "You MUST NEVER:" in request
    assert "derive, copy, resemble, morph, or reuse ANY person" in request
    assert "exactly one json object" in request.lower()
    assert "Use a calm interior" in request


def test_saved_plan_loads_only_while_every_input_matches(pipeline_config, tmp_path):
    product = ProductData(asin="B0PLAN0002", title="Women's linen shirt",
                          category="Clothing", scrape_status="ok")
    digest = planning.plan_input_digest(pipeline_config, product, ["a" * 64], "notes")
    plan = planning.create_plan(json.dumps(sample_plan()), asin=product.asin,
                                input_digest=digest, model_required=True)
    path = tmp_path / "prompts" / "gemini_plan.json"
    planning.save_plan(path, plan)
    assert planning.load_plan(path, product.asin, digest)["model_identity"]
    assert planning.load_plan(path, product.asin, "b" * 64) is None
    assert planning.load_plan(path, "B0OTHER001", digest) is None


def test_build_bundle_wraps_each_planned_body_with_the_fidelity_contract(pipeline_config):
    product = ProductData(asin="B0PLAN0003", title="Women's cotton kurti",
                          category="Clothing", scrape_status="ok")
    plan = planning.create_plan(
        json.dumps(sample_plan()), asin=product.asin,
        input_digest=planning.plan_input_digest(pipeline_config, product, [], ""),
        model_required=True)
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin),
                             pipeline_config, plan=plan)
    assert [item["slot_id"] for item in bundle] == list(SLOT_IDS)
    assert {item["prompt_source"] for item in bundle} == {"gemini-plan"}
    for item in bundle:
        assert "Planned panel" in item["prompt"]
        assert "SOURCE OF TRUTH:" in item["prompt"]
        assert "OUTPUT: Compose one portrait image at approximately 3:4" in item["prompt"]
    saved = pipeline_config.asin_dir(product.asin) / "prompts" / "prompts.json"
    document = json.loads(saved.read_text(encoding="utf-8"))
    assert document["planned_by"] == "gemini"
    assert document["casting"]["source"] == "gemini"
    assert "A tall woman with warm brown skin" in document["casting"]["model_card"]


def test_planning_caps_references_to_the_provider_limit(pipeline_config, monkeypatch):
    """A gallery larger than the upload limit must still reach the planner."""
    from PIL import Image

    from src.pipeline import Pipeline

    product = ProductData(asin="B0PLAN0005", title="Women's cotton kurti",
                          category="Clothing", scrape_status="ok")
    directory = pipeline_config.asin_dir(product.asin)
    (directory / "base_images").mkdir(parents=True)
    refs = []
    for index in range(8):
        path = directory / "base_images" / f"{index + 1:02d}.jpg"
        Image.new("RGB", (600, 800), (index * 30, 40, 90)).save(path)
        refs.append(path)
    uploads = []

    class Planner:
        supports_planning = True

        def __init__(self, cfg, **_kwargs):
            self.limit = int(cfg.get("gemini.max_reference_images"))

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def plan_prompts(self, _request, reference_images):
            # The real drivers refuse an oversized attachment set.
            if len(reference_images) > self.limit:
                raise RuntimeError("references exceed the configured limit")
            uploads.append(list(reference_images))
            return json.dumps(sample_plan())

    monkeypatch.setattr("src.pipeline.get_driver", lambda _cfg: Planner)
    plan = Pipeline(pipeline_config)._ensure_plan(product.asin, product, refs, "")
    assert plan is not None and plan["provider"] == "gemini"
    assert uploads == [refs[:6]]
    assert planning.plan_path(directory).is_file()


def test_hard_goods_plan_keeps_product_only_model_card(pipeline_config):
    product = ProductData(asin="B0PLAN0004", title="Steel water bottle",
                          category="Kitchen", scrape_status="ok")
    plan = planning.create_plan(
        json.dumps(sample_plan(model_identity={})), asin=product.asin,
        input_digest="digest", model_required=False)
    bundle, _ = build_bundle(product, pipeline_config.asin_dir(product.asin),
                             pipeline_config, plan=plan)
    assert all("No people or human body parts" in item["prompt"] for item in bundle)

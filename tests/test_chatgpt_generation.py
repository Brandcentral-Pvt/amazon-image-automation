"""Offline contracts for the ChatGPT website driver; no browser or account needed."""
from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image

from src.chatgpt_web import ChatGPTSubmissionUncertain, ChatGPTWeb
from src.models import ProductData
from src.planning import create_plan, load_plan, plan_path
from src.prompts import build_bundle
from src.utils import image_fingerprint


def png(color: str = "blue", size: tuple[int, int] = (1000, 1333)) -> bytes:
    stream = io.BytesIO()
    Image.new("RGB", size, color).save(stream, "PNG")
    return stream.getvalue()


def test_chatgpt_image_capture_uses_shared_output_validation(pipeline_config, tmp_path):
    driver = ChatGPTWeb(pipeline_config)
    reference = tmp_path / "reference.png"
    reference.write_bytes(png("red"))
    destination = tmp_path / "generated" / "01_hero_white.png"
    driver._new_chat = Mock()
    driver._upload_images = Mock()
    driver._submit = Mock()
    driver._wait_image = Mock()
    driver._collect_images = Mock(return_value=[png()])

    result = driver.generate_image("Create one clear product image", [reference], destination)

    assert result["ok"] is True
    assert Path(result["path"]) == destination
    with Image.open(destination) as image:
        assert image.format == "PNG"
        assert image.size == (750, 1000)
    driver._new_chat.assert_called_once_with()
    driver._upload_images.assert_called_once_with([reference])
    driver._submit.assert_called_once_with("Create one clear product image")
    assert image_fingerprint(destination) not in {image_fingerprint(reference)}


def test_uncertain_chatgpt_send_is_not_retried(pipeline_config, tmp_path):
    driver = ChatGPTWeb(pipeline_config)
    reference = tmp_path / "reference.png"
    reference.write_bytes(png("red"))
    driver._new_chat = Mock()
    driver._upload_images = Mock()
    driver._submit = Mock(side_effect=ChatGPTSubmissionUncertain("ambiguous"))
    driver._wait_image = Mock()
    driver._collect_images = Mock()

    with pytest.raises(ChatGPTSubmissionUncertain):
        driver.generate_image("Create image", [reference], tmp_path / "slot.png")

    driver._submit.assert_called_once_with("Create image")
    driver._wait_image.assert_not_called()
    driver._collect_images.assert_not_called()


def test_chatgpt_plan_is_provider_bound_and_prompt_uses_plan(pipeline_config, tmp_path):
    product = ProductData(asin="B012345678", title="Blue cotton shirt", category="apparel",
                          scrape_status="ok", bullets=["Cotton woven shirt"])
    plan_text = '{"model_identity":{"presentation":"adult woman","age_group":"Adult",' \
                '"description":"Fictional model with short dark hair and warm brown skin",' \
                '"rationale":"Neutral catalog presentation"},"background_family":"warm studio",' \
                '"panels":[' + ",".join(
                    '{"slot_id":"%s","prompt":"Show the exact shirt in a clear supported view with no invented details."}' % sid
                    for sid in ("01_hero_white", "02_back_view", "03_side_view", "04_craft_story",
                                "05_lifestyle", "06_styling_lookbook", "07_usp_infographic", "08_product_guide")) + ']}'
    digest = "a" * 64
    plan = create_plan(plan_text, asin=product.asin, input_digest=digest,
                       model_required=True, provider="chatgpt")
    path = plan_path(tmp_path)
    path.parent.mkdir(parents=True)
    from src.utils import write_json
    write_json(path, plan)

    assert load_plan(path, product.asin, digest, provider="chatgpt") is not None
    assert load_plan(path, product.asin, digest, provider="gemini") is None
    pipeline_config.data.setdefault("generation", {})["provider"] = "chatgpt"
    bundle, _ = build_bundle(product, tmp_path, pipeline_config, plan=plan)
    assert len(bundle) == 8
    assert bundle[0]["prompt_source"] == "chatgpt-plan"
    assert "Create one new image" in bundle[0]["prompt"]
    assert "pure white (#FFFFFF)" in bundle[0]["prompt"]
    assert "SOURCE OF TRUTH:" in bundle[0]["prompt"]

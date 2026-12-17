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


def capture_driver(pipeline_config):
    driver = ChatGPTWeb(pipeline_config)
    for step in ("_new_chat", "_upload_images", "_submit", "_wait_image"):
        setattr(driver, step, Mock())
    return driver


def test_generated_image_is_taken_from_the_viewer_download_first(pipeline_config, tmp_path):
    driver = capture_driver(pipeline_config)
    reference = tmp_path / "reference.png"
    reference.write_bytes(png("red"))
    destination = tmp_path / "generated" / "01_hero_white.png"
    driver._download_image = Mock(return_value=png("green"))
    driver._collect_images = Mock(return_value=[png("blue")])

    result = driver.generate_image("Create one clear product image", [reference], destination)

    assert result["capture"] == "download"
    driver._download_image.assert_called_once_with(destination)
    # The on-page copy is not read at all when the download is valid.
    driver._collect_images.assert_not_called()
    with Image.open(destination) as image:
        assert image.size == (750, 1000)
        assert image.getpixel((10, 10))[1] > 100 > image.getpixel((10, 10))[2]


def test_page_image_is_used_when_the_download_route_is_unavailable(pipeline_config, tmp_path):
    driver = capture_driver(pipeline_config)
    reference = tmp_path / "reference.png"
    reference.write_bytes(png("red"))
    destination = tmp_path / "generated" / "01_hero_white.png"
    driver._download_image = Mock(return_value=None)
    driver._collect_images = Mock(return_value=[png("blue")])

    result = driver.generate_image("Create one clear product image", [reference], destination)

    assert result["capture"] == "page"
    assert destination.is_file()


def test_no_image_from_either_route_fails_the_slot(pipeline_config, tmp_path):
    driver = capture_driver(pipeline_config)
    reference = tmp_path / "reference.png"
    reference.write_bytes(png("red"))
    driver._download_image = Mock(return_value=None)
    driver._collect_images = Mock(return_value=[])
    with pytest.raises(Exception, match="no downloadable image"):
        driver.generate_image("Create image", [reference], tmp_path / "generated" / "slot.png")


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
                                "05_lifestyle", "06_styling_lookbook", "07_feature_highlight", "08_detail_closeup")) + ']}'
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


class FakePage:
    """Answers the driver's page scripts from scripted states, without a browser."""

    def __init__(self, attachments=(), signed_out=False, users=0, assistants=0,
                 streaming=(), texts=(), upload_notice="", image_sources=()):
        self.upload_notice = upload_notice
        self.image_sources = list(image_sources)
        self.image_checks = 0
        self.attachments = list(attachments)
        self.signed_out = signed_out
        self.users, self.assistants = users, assistants
        self.streaming, self.texts = list(streaming), list(texts)
        self.attachment_checks = 0
        self.visited = []

    def goto(self, url, **_kwargs):
        self.visited.append(url)

    def wait_for_timeout(self, _ms):
        pass

    def wait_for_load_state(self, *_args, **_kwargs):
        pass

    def evaluate(self, script, *_args):
        from src import chatgpt_web as web
        if script == web.COMPOSER_ATTACHMENTS:
            self.attachment_checks += 1
            return self.attachments.pop(0) if len(self.attachments) > 1 else self.attachments[0]
        if script == web.SIGNED_OUT:
            return self.signed_out
        if script == web.UPLOAD_LIMIT:
            return self.upload_notice
        if script == web.REPLY_IMAGE_SOURCES:
            self.image_checks += 1
            return (self.image_sources.pop(0) if len(self.image_sources) > 1
                    else self.image_sources[0])
        if script == web.COUNT_USER:
            return self.users
        if script == web.COUNT_ASSISTANT:
            return self.assistants
        if script == web.LAST_ASSISTANT_STREAMING:
            return self.streaming.pop(0) if len(self.streaming) > 1 else self.streaming[0]
        if script == web.LAST_ASSISTANT_TEXT:
            return self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
        raise AssertionError("unexpected page script")


def attached(removable=0, previews=0, files=0, pending=0):
    return {"removable": removable, "previews": previews, "files": files, "pending": pending}


def references(tmp_path, count):
    paths = []
    for index in range(count):
        path = tmp_path / f"reference-{index}.png"
        path.write_bytes(png((40 * index, 30, 90), (600, 800)))
        paths.append(path)
    return paths


def test_every_observed_chatgpt_message_markup_is_recognised():
    from src import chatgpt_web as web

    # Signed-in headings and reply block, signed-out list items, and the older markup.
    for marker in ('data-conversation-role="assistant"', 'data-chatgpt-assistant-response',
                   'data-message-role="assistant"', 'data-message-author-role="assistant"'):
        for script in (web.COUNT_ASSISTANT, web.LAST_ASSISTANT_TEXT,
                       web.REPLY_IMAGE_SOURCES, web.COLLECT_IMAGES):
            assert marker in script
    for marker in ('data-conversation-role="user"', 'data-message-role="user"',
                   'data-message-author-role="user"'):
        assert marker in web.COUNT_USER
    for state in ("data-message-streaming", "data-talvt-turn-state"):
        assert state in web.LAST_ASSISTANT_STREAMING
    assert "#mobile-composer-prompt" in web.prompt_box_selectors(Mock(get=Mock(return_value="")))


def test_image_wait_ignores_a_preview_that_is_still_changing(pipeline_config):
    driver = ChatGPTWeb(pipeline_config)
    driver._stop_visible = Mock(return_value=False)
    driver._baseline_assistant = 0
    final = ["blob:final|1086x1448"]
    driver.page = FakePage(streaming=[False], image_sources=[
        [], ["blob:preview|512x512"], final, final, final, final])
    driver._wait_image()
    # Nothing, a preview, then the same finished image on four checks in a row.
    assert driver.page.image_checks == 6


def test_image_wait_does_not_return_while_the_page_reports_generation(pipeline_config):
    pipeline_config.data["chatgpt"] = {"generation_timeout_sec": 0.05}
    driver = ChatGPTWeb(pipeline_config)
    driver._stop_visible = Mock(return_value=True)
    driver._baseline_assistant = 0
    driver._collect_images = Mock(return_value=[])
    driver.page = FakePage(assistants=1, streaming=[False], texts=[""],
                           image_sources=[["blob:partial|1086x1448"]])
    with pytest.raises(ChatGPTSubmissionUncertain):
        driver._wait_image()


def test_upload_waits_for_the_finished_composer_set_not_the_file_input(pipeline_config, tmp_path):
    driver = ChatGPTWeb(pipeline_config)
    driver._file_input = Mock(return_value=Mock())
    # The input briefly holds the files, then the site clears it and shows previews.
    driver.page = FakePage(attachments=[
        attached(files=2), attached(removable=2, previews=2, pending=1),
        attached(removable=2, previews=2), attached(removable=2, previews=2)])
    driver._upload_images(references(tmp_path, 2))
    assert driver.page.attachment_checks == 4


def test_partial_upload_while_signed_out_reports_sign_in_not_a_vague_failure(pipeline_config, tmp_path):
    pipeline_config.data["chatgpt"] = {"upload_timeout_sec": 0.05}
    driver = ChatGPTWeb(pipeline_config)
    driver._file_input = Mock(return_value=Mock())
    driver.page = FakePage(attachments=[attached(removable=4, previews=4)], signed_out=True)
    with pytest.raises(Exception, match=r"signed out.*expected 6, observed 4"):
        driver._upload_images(references(tmp_path, 6))
    driver.page = FakePage(attachments=[attached(removable=4, previews=4)])
    with pytest.raises(Exception, match=r"not confirmed: expected 6, observed 4"):
        driver._upload_images(references(tmp_path, 6))


def test_used_up_upload_allowance_is_a_batch_stopping_limit(pipeline_config, tmp_path, monkeypatch):
    from itertools import count

    from src import chatgpt_web as web

    # Each clock read advances two seconds, so the empty composer is noticed at once.
    clock = count(0, 2)
    monkeypatch.setattr(web.time, "monotonic", lambda: next(clock))
    driver = ChatGPTWeb(pipeline_config)
    selection = Mock()
    driver._file_input = Mock(return_value=selection)
    driver.page = FakePage(
        attachments=[attached()],
        upload_notice="Get Plus for more uploads. Or wait 23 hours to upload again")
    with pytest.raises(web.ChatGPTLimitReached, match="wait 23 hours to upload again") as raised:
        driver._upload_images(references(tmp_path, 2))
    assert raised.value.stops_batch is True
    # The files were selected once and never re-sent after the notice.
    assert selection.set_input_files.call_count == 1


def test_empty_composer_without_a_limit_notice_selects_the_files_again(pipeline_config, tmp_path, monkeypatch):
    from itertools import count

    from src import chatgpt_web as web

    clock = count(0, 2)
    monkeypatch.setattr(web.time, "monotonic", lambda: next(clock))
    driver = ChatGPTWeb(pipeline_config)
    selection = Mock()
    driver._file_input = Mock(return_value=selection)
    # The page ignored the first selection, then shows both previews.
    driver.page = FakePage(attachments=[attached(), attached(),
                                        attached(removable=2, previews=2)])
    driver._upload_images(references(tmp_path, 2))
    assert selection.set_input_files.call_count == 2


def test_new_chat_requires_a_signed_in_empty_conversation(pipeline_config):
    driver = ChatGPTWeb(pipeline_config)
    driver._editor_visible = Mock(return_value=True)
    driver.page = FakePage()
    driver._new_chat()
    assert driver.page.visited == ["https://chatgpt.com/"]
    driver.page = FakePage(signed_out=True)
    with pytest.raises(Exception, match="signed out"):
        driver._new_chat()
    driver.page = FakePage(users=1, assistants=1)
    with pytest.raises(Exception, match="empty conversation"):
        driver._new_chat()


def test_plan_text_is_not_captured_while_the_reply_is_still_streaming(pipeline_config):
    driver = ChatGPTWeb(pipeline_config)
    driver._stop_visible = Mock(return_value=False)
    driver._baseline_assistant = 0
    # Unchanged text across several checks is not completion while it streams.
    driver.page = FakePage(assistants=1, streaming=[True, True, True, True, False],
                           texts=['{"panels": [...]}'])
    assert driver._wait_text() == '{"panels": [...]}'
    assert driver.page.streaming == [False]


class ParallelHarness:
    """Independent fake tab drivers with deterministic clock and resource counts."""
    def __init__(self, cfg, monkeypatch, *, fail_upload=False, no_images=False):
        from src import chatgpt_web as web
        self.web = web
        self.driver = ChatGPTWeb(cfg)
        self.driver._ctx = object()
        self.driver._prepare_validator = Mock(return_value=object())
        self.driver._parallel_driver = self.open
        self.driver._close_parallel_driver = self.close
        self.tabs, self.submitted, self.closed = [], [], []
        self.peak = self.clock = 0
        self.fail_upload, self.no_images = fail_upload, no_images
        monkeypatch.setattr(web.time, "monotonic", lambda: self.clock)
        monkeypatch.setattr(web.time, "sleep", lambda seconds: setattr(self, "clock", self.clock + seconds))

    def open(self):
        tab = Mock()
        tab._baseline_assistant = len(self.tabs) + 2
        tab._new_chat = Mock()
        tab._upload_images = Mock(side_effect=self.web.ChatGPTLimitReached("Upload limit")
                                  if self.fail_upload and self.tabs else None)
        tab._submit = Mock(side_effect=lambda prompt: self.submitted.append(prompt))
        tab._generating = Mock(return_value=False)
        tab._capture_image = Mock(side_effect=lambda dest, validator: {"ok": True, "path": str(dest)})
        tab.page.evaluate = Mock(return_value=[] if self.no_images else ["generated-image"])
        self.tabs.append(tab)
        self.peak = max(self.peak, len(self.tabs) - len(self.closed))
        return tab

    def close(self, tab):
        assert tab not in self.closed
        self.closed.append(tab)


def parallel_tasks(tmp_path, count=5):
    return [{"slot_id": f"0{i}_slot", "prompt": f"prompt {i}",
             "reference_images": [tmp_path / "reference.png"], "dest": tmp_path / f"{i}.png"}
            for i in range(2, 2 + count)]


def test_parallel_tab_cap_baselines_and_completion(pipeline_config, monkeypatch, tmp_path):
    harness = ParallelHarness(pipeline_config, monkeypatch)
    tasks = parallel_tasks(tmp_path)
    successes, errors = [], []
    result = harness.driver.generate_parallel(
        tasks, parallel_tabs=2, on_slot_success=lambda sid, r: successes.append(sid),
        on_slot_error=lambda *args: errors.append(args))
    assert result == {"ok": 5, "failed": 0}
    assert harness.peak == 2
    assert len(harness.closed) == len(harness.tabs) == 5
    assert sorted(successes) == sorted(t["slot_id"] for t in tasks)
    assert not errors
    for tab, task in zip(harness.tabs, tasks):
        tab._upload_images.assert_called_once_with(task["reference_images"])
        tab._submit.assert_called_once_with(task["prompt"])
        tab.page.evaluate.assert_called_with(harness.web.REPLY_IMAGE_SOURCES, tab._baseline_assistant)


def test_parallel_upload_limit_stops_pending_but_drains_submitted(pipeline_config, monkeypatch, tmp_path):
    harness = ParallelHarness(pipeline_config, monkeypatch, fail_upload=True)
    errors, successes = [], []
    result = harness.driver.generate_parallel(
        parallel_tasks(tmp_path), parallel_tabs=2,
        on_slot_success=lambda sid, result: successes.append(sid),
        on_slot_error=lambda sid, exc, attempt: errors.append((sid, attempt)))
    assert harness.submitted == ["prompt 2"]
    assert result == {"ok": 1, "failed": 4}
    assert successes == ["02_slot"]
    assert errors == [("03_slot", 1), ("04_slot", 0), ("05_slot", 0), ("06_slot", 0)]
    assert len(harness.closed) == 2


def test_parallel_timeout_is_bounded_and_never_resends(pipeline_config, monkeypatch, tmp_path):
    harness = ParallelHarness(pipeline_config, monkeypatch, no_images=True)
    pipeline_config.data.setdefault("chatgpt", {})["generation_timeout_sec"] = 3
    errors = []
    result = harness.driver.generate_parallel(parallel_tasks(tmp_path, 3), parallel_tabs=1,
                                              on_slot_error=lambda sid, exc, attempt: errors.append(exc))
    assert result == {"ok": 0, "failed": 3}
    assert harness.submitted == ["prompt 2"]
    assert isinstance(errors[0], ChatGPTSubmissionUncertain)
    assert harness.clock <= 5
    assert len(harness.closed) == 1


def test_parallel_cancel_closes_tabs_without_retry(pipeline_config, monkeypatch, tmp_path):
    from src.pipeline import PipelineCancelled
    harness = ParallelHarness(pipeline_config, monkeypatch)

    def cancel_after_submit():
        if harness.submitted:
            raise PipelineCancelled("cancelled")

    with pytest.raises(PipelineCancelled):
        harness.driver.generate_parallel(parallel_tasks(tmp_path), parallel_tabs=2,
                                         check_control=cancel_after_submit)
    assert len(harness.closed) == len(harness.tabs) == 1
    assert harness.submitted == ["prompt 2"]

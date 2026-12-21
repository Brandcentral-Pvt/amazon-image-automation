"""Offline regressions for Gemini's actual capture, isolation and download contracts."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, PngImagePlugin

from src.browser import copy_profile, ensure_chrome_profile, launch_gemini_context
from src.config import Config
from src.downloader import download_base_images, _allowed_image_url
from src.gemini_web import (
    GeminiError, GeminiSubmissionUncertain, GeminiWeb,
    JS_COUNT_BLOCKS, JS_COUNT_LAST, JS_LAST_TEXT, JS_UPLOAD_PENDING,
    JS_GENERATED_SOURCES, JS_NEW_GENERATED,
    JS_UPLOAD_PREVIEWS, JS_USER_MESSAGES,
)
from src.models import ProductData
from src.utils import image_fingerprint


def picture(color="blue", size=(750, 1000), fmt="PNG", metadata=False):
    stream = io.BytesIO()
    extra = {}
    if metadata:
        info = PngImagePlugin.PngInfo()
        info.add_text("Description", "different container, same pixels")
        extra["pnginfo"] = info
    Image.new("RGB", size, color).save(stream, format=fmt, **extra)
    return stream.getvalue()


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cfg = Config({"output": {"root": str(self.root)},
                           "studio": {"panel_width": 900, "panel_height": 1200},
                           "gemini": {"image_check": {"min_long_side_px": 1000,
                                                       "aspect_tolerance": 0.03},
                                      "between_slots_sec": [0, 0],
                                      "new_chat_timeout_sec": 1,
                                      "upload_timeout_sec": 1}})
        self.driver = GeminiWeb(self.cfg)
        self.ref = self.root / "reference.png"
        self.ref.write_bytes(picture("red"))
        self.driver._ref_hashes = {image_fingerprint(self.ref)}

    def tearDown(self):
        self.temp.cleanup()

    def test_rejects_reference_pixels_despite_changed_png_metadata(self):
        with self.assertRaisesRegex(GeminiError, "reference"):
            self.driver._save_candidate(picture("red", metadata=True), self.root / "slot.png")
        self.assertFalse((self.root / "slot.png").exists())

    def test_encodes_true_png_and_exact_dimensions_from_jpeg(self):
        target = self.root / "slot.png"
        self.driver._save_candidate(picture(fmt="JPEG"), target)
        with Image.open(target) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (900, 1200))
        self.assertFalse(list(self.root.glob(".tmp_*")))

    def test_contains_entire_picture_without_cropping(self):
        raw = io.BytesIO()
        image = Image.new("RGB", (730, 1000), "blue")
        image.putpixel((0, 0), (0, 255, 0))
        image.save(raw, "PNG")
        target = self.root / "slot.png"
        self.driver._save_candidate(raw.getvalue(), target)
        with Image.open(target) as actual:
            self.assertEqual(actual.size, (900, 1200))
            self.assertEqual(actual.getpixel((0, 600)), (255, 255, 255))
            self.assertEqual(actual.getpixel((450, 600)), (0, 0, 255))

    def test_rejects_duplicate_from_completed_resume_files(self):
        accepted = self.root / "accepted.png"
        self.driver._save_candidate(picture(), accepted)
        resumed = GeminiWeb(self.cfg)
        resumed.set_completed_images([accepted])
        with self.assertRaisesRegex(GeminiError, "completed panel"):
            resumed._save_candidate(picture(), self.root / "next.png")

    def test_rejected_capture_can_be_removed_from_acceptance_baseline(self):
        self.driver._save_candidate(picture(), self.root / "rejected.png")
        self.driver.set_completed_images([])
        self.driver._save_candidate(picture(), self.root / "replacement.png")
        self.assertTrue((self.root / "replacement.png").is_file())

    def test_retry_keeps_completed_fingerprints(self):
        accepted = self.root / "accepted.png"
        accepted.write_bytes(picture())
        self.driver.set_completed_images([accepted])
        expected = set(self.driver._seen_hashes)
        def fresh_batch(**_):
            self.driver._seen_hashes = set()
        self.driver.begin_batch = Mock(side_effect=fresh_batch)
        self.driver.restart_batch([self.ref])
        self.assertEqual(self.driver._seen_hashes, expected)

    def test_failed_atomic_replace_preserves_previous_file(self):
        target = self.root / "slot.png"
        target.write_bytes(b"previous accepted file")
        with patch("src.gemini_web.os.replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                self.driver._save_candidate(picture(), target)
        self.assertEqual(target.read_bytes(), b"previous accepted file")
        self.assertFalse(list(self.root.glob(".tmp_*")))

    def test_invalid_candidate_preserves_existing_file_atomically(self):
        target = self.root / "slot.png"
        target.write_bytes(b"previous file")
        for raw in (b"corrupt", picture(size=(100, 150)), picture(size=(1000, 750))):
            with self.subTest(raw_size=len(raw)), self.assertRaises(GeminiError):
                self.driver._save_candidate(raw, target)
            self.assertEqual(target.read_bytes(), b"previous file")
        self.assertFalse(list(self.root.glob(".tmp_*")))

    def prepared_generation(self):
        driver = self.driver
        driver._attachments_ready = driver._refs_attached = True
        driver.upload_images = Mock()
        driver.wait_for_generation = Mock()
        driver.download_via_button = Mock(return_value=None)
        def sent(_prompt):
            driver._submission_attempted = True
            driver._attachments_ready = False
        driver.send_prompt = Mock(side_effect=sent)
        driver.collect_images = Mock(return_value=[{"bytes": picture()}])
        return driver

    def test_real_generation_path_cleans_state_paces_and_rejects_repeat(self):
        driver = self.prepared_generation()
        with patch("src.gemini_web.human_delay") as pacing:
            driver.generate_image("a complete image prompt", [self.ref], self.root / "one.png")
            with self.assertRaisesRegex(GeminiSubmissionUncertain, "automatic resend stopped"):
                driver.generate_image("a second image prompt", [self.ref], self.root / "two.png")
            self.assertEqual(pacing.call_count, 2)
        driver.upload_images.assert_called_once_with([self.ref])
        self.assertIsNone(driver._pending_dest)
        self.assertIsNone(driver._handled_download)
        self.assertEqual(driver._pending_files, [])
        self.assertFalse((self.root / "two.png").exists())

    def test_error_cleans_routing_without_sending_second_prompt(self):
        driver = self.prepared_generation()
        def uncertain(_):
            driver._submission_attempted = True
            raise GeminiSubmissionUncertain("ambiguous")
        driver.send_prompt.side_effect = uncertain
        with patch("src.gemini_web.human_delay") as pacing:
            with self.assertRaises(GeminiSubmissionUncertain):
                driver.generate_image("prompt", [self.ref], self.root / "one.png")
            pacing.assert_called_once()
        driver.send_prompt.assert_called_once()
        self.assertIsNone(driver._pending_dest)

    def test_tools_menu_activates_image_generation_when_model_picker_does_not(self):
        driver = self.driver
        driver.page = Mock()
        driver._image_mode_active = Mock(return_value=False)
        driver._click_first = Mock(side_effect=[None, 'button[aria-label*="Tools" i]'])
        driver._click_create_image_label = Mock(return_value=True)
        driver._set_aspect_ratio_ui_xpath = Mock(return_value=True)
        self.assertTrue(driver._pick_image_model())
        self.assertEqual(driver._click_first.call_count, 2)
        self.assertIn('Tools', str(driver._click_first.call_args_list[1]))
        driver._click_create_image_label.assert_called_once()
        driver._set_aspect_ratio_ui_xpath.assert_called_once()

    def test_active_image_chip_is_not_toggled_off_for_every_slot(self):
        driver = self.driver
        driver._image_mode_active = Mock(return_value=True)
        driver._click_first = Mock()
        self.assertTrue(driver._pick_image_model())
        driver._click_first.assert_not_called()

    def test_failed_image_mode_generates_safe_diagnostics_without_sending_prompt(self):
        driver = self.driver
        driver.page = Mock()
        driver._pick_image_model = Mock(return_value=False)
        driver._record_image_mode_diagnostics = Mock()
        self.assertFalse(driver.ensure_image_model())
        self.assertEqual(driver._pick_image_model.call_count, 2)
        driver._record_image_mode_diagnostics.assert_called_once()

    def test_images_health_only_requires_visible_editor_before_prompt(self):
        driver = self.driver
        driver.page = Mock()
        driver.page.url = "https://gemini.google.com/images"
        editor = Mock()
        driver._find_prompt_box = Mock(return_value=editor)
        report = driver.health_check()
        self.assertEqual(report, {"healthy": True, "missing": [], "checked": ["prompt_box"]})
        driver._find_prompt_box.return_value = None
        report = driver.health_check()
        self.assertFalse(report["healthy"])
        self.assertEqual(report["missing"], ["prompt_box"])

    def test_mode_setting_must_succeed_before_submission(self):
        driver = self.prepared_generation()
        self.cfg.data["gemini"]["ensure_image_model"] = True
        self.cfg.data["gemini"]["ensure_image_model_every_slot"] = True
        driver.ensure_image_model = Mock(return_value=False)
        with self.assertRaisesRegex(GeminiError, "image generation mode"):
            driver.generate_image("prompt", [self.ref], self.root / "one.png")
        driver.send_prompt.assert_not_called()

    def test_new_chat_per_slot_uses_restart_before_second_capture(self):
        driver = self.prepared_generation()
        self.cfg.data["gemini"]["new_chat_per_slot"] = True
        driver._slots_generated = 1
        driver.restart_batch = Mock()
        with patch("src.gemini_web.human_delay"):
            driver.generate_image("prompt", [self.ref], self.root / "one.png")
        driver.restart_batch.assert_called_once_with(reference_images=[self.ref])

    def test_stray_download_cannot_overwrite_accepted_slot(self):
        target = self.root / "slot.png"
        target.write_bytes(b"accepted pixels")
        self.driver._pending_dest = target
        download = Mock(suggested_filename="slot.png")
        download.save_as.side_effect = lambda path: Path(path).write_bytes(b"stray")
        self.driver._on_download(download)
        self.assertEqual(target.read_bytes(), b"accepted pixels")
        self.assertEqual(len(list((self.root / "_downloads").iterdir())), 1)
        self.assertIsNone(self.driver._handled_download)

    def test_missing_or_excessive_references_fail_before_upload(self):
        self.driver.page = Mock()
        for paths in ([], [self.root / "missing.png"], [self.ref] * 7):
            with self.subTest(count=len(paths)), self.assertRaises(GeminiError):
                self.driver.upload_images(paths)
        self.driver.page.evaluate.assert_not_called()

    def test_existing_composer_attachments_fail_before_any_upload(self):
        self.driver._preview_count = Mock(return_value=1)
        self.driver.find_file_input = Mock()
        with self.assertRaisesRegex(GeminiError, "already contains attachments"):
            self.driver.upload_images([self.ref])
        self.driver.find_file_input.assert_not_called()
        self.assertEqual(self.driver._pending_files, [])

    def test_upload_preview_detection_ignores_composer_control_images(self):
        """The account avatar is a blob image inside a button, not an attachment."""
        self.assertIn("uploader-file-preview", JS_UPLOAD_PREVIEWS)
        self.assertIn("gem-media-attachment", JS_UPLOAD_PREVIEWS)
        self.assertIn("button, gem-icon", JS_UPLOAD_PREVIEWS)
        self.assertIn("width >= 48", JS_UPLOAD_PREVIEWS)

    def test_exact_completed_upload_count_required(self):
        other = self.root / "other.png"
        other.write_bytes(picture("green"))
        clock = [0.0]
        driver = self.driver
        page = Mock()
        driver.page = page
        page.wait_for_timeout.side_effect = lambda milliseconds: clock.__setitem__(0, clock[0] + milliseconds / 1000)
        uploaded = [False]
        file_input = Mock()
        file_input.set_input_files.side_effect = lambda _: uploaded.__setitem__(0, True)
        driver.find_file_input = Mock(return_value=file_input)
        driver._preview_count = lambda: 1 if uploaded[0] else 0
        page.evaluate.return_value = 0
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(GeminiError, "expected 2, observed 1"):
                driver.upload_images([self.ref, other])
        self.assertEqual(driver._pending_files, [])
        self.assertFalse(driver._attachments_ready)

    def test_upload_waits_until_progress_disappears(self):
        clock = [0.0]
        driver = self.driver
        page = Mock()
        driver.page = page
        self.cfg.data["gemini"]["upload_timeout_sec"] = 3
        page.wait_for_timeout.side_effect = lambda milliseconds: clock.__setitem__(0, clock[0] + milliseconds / 1000)
        uploaded = [False]
        direct = Mock()
        direct.set_input_files.side_effect = lambda _: uploaded.__setitem__(0, True)
        driver.find_file_input = Mock(return_value=direct)
        driver._preview_count = lambda: int(uploaded[0])
        page.evaluate.side_effect = lambda script: 1 if script == JS_UPLOAD_PENDING and clock[0] < 0.5 else 0
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            self.assertEqual(driver.upload_images([self.ref]), 1)
        self.assertGreaterEqual(clock[0], 1)
        self.assertTrue(driver._attachments_ready)

    def test_selector_string_is_one_full_selector(self):
        selector = 'button[aria-label="New chat"]'
        page = Mock()
        self.driver.page = page
        page.locator.return_value.first.count.return_value = 1
        page.locator.return_value.first.is_visible.return_value = True
        self.assertEqual(self.driver._click_first(selector), selector)
        page.locator.assert_called_once_with(selector)

    def test_new_chat_fails_if_old_response_history_remains(self):
        driver = self.driver
        page = Mock()
        driver.page = page
        clock = [0.0]
        page.wait_for_timeout.side_effect = lambda milliseconds: clock.__setitem__(0, clock[0] + milliseconds / 1000)
        driver._cool_down_on_block = driver._dismiss_overlays = Mock()
        driver._click_first = Mock(return_value="clicked")
        driver._preview_count = Mock(return_value=0)
        page.evaluate.side_effect = lambda script: 1 if script == JS_COUNT_BLOCKS else []
        page.locator.return_value.first.evaluate.return_value = ""
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(GeminiError, "isolation failed"):
                driver.new_chat()

    def test_new_chat_accepts_only_empty_history_composer_and_attachments(self):
        driver = self.driver
        page = Mock()
        driver.page = page
        driver._cool_down_on_block = driver._dismiss_overlays = Mock()
        driver._click_first = Mock(return_value="clicked")
        driver._preview_count = Mock(return_value=0)
        page.evaluate.side_effect = lambda script: 0 if script == JS_COUNT_BLOCKS else []
        page.locator.return_value.first.evaluate.return_value = ""
        driver.new_chat()
        self.assertFalse(driver._refs_attached)
        self.assertFalse(driver._attachments_ready)

    def test_ambiguous_send_click_has_no_enter_fallback(self):
        driver = self.driver
        page = Mock()
        driver.page = page
        prompt = "Create one accurate product image"
        box = Mock()
        box.evaluate.return_value = prompt
        send = Mock()
        send.click.side_effect = TimeoutError("reply unknown")
        send.is_visible.return_value = send.is_enabled.return_value = True
        stop = Mock()
        stop.count.return_value = 0
        buttons = Mock()
        buttons.count.return_value = 1
        buttons.nth.return_value = send
        def locator(selector):
            if "Stop" in selector:
                return stop
            if "Send" in selector:
                return buttons
            return Mock(first=box)
        page.locator.side_effect = locator
        page.evaluate.side_effect = lambda script, *_: [] if script in (JS_USER_MESSAGES, JS_GENERATED_SOURCES) else 0
        with self.assertRaises(GeminiSubmissionUncertain) as raised:
            driver.send_prompt(prompt)
        self.assertTrue(raised.exception.unsafe_to_retry)
        send.click.assert_called_once()
        page.keyboard.press.assert_not_called()

    def test_gemini_error_reply_is_reported_immediately(self):
        driver = self.driver
        page = Mock()
        driver.page = page
        driver._baseline_blocks = 2
        clock = [0.0]
        page.wait_for_timeout.side_effect = lambda milliseconds: clock.__setitem__(0, clock[0] + milliseconds / 1000)
        error_text = "I encountered an error doing what you asked. Could you try again?"

        def evaluate(script):
            if script == JS_COUNT_BLOCKS:
                return 3
            if script == JS_COUNT_LAST:
                return 0
            if script == JS_LAST_TEXT:
                return error_text
            return 0

        page.evaluate.side_effect = evaluate
        stop = Mock()
        stop.count.return_value = 0
        page.locator.return_value = stop
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(GeminiError, "I encountered an error doing what you asked"):
                driver.wait_for_generation()
        self.assertLess(clock[0], float(self.cfg.get("gemini.generation_timeout_sec", 180)))

    def test_error_reply_is_reported_even_if_stop_button_lingers(self):
        driver = self.driver
        page = Mock()
        driver.page = page
        driver._baseline_blocks = 0
        self.cfg.data["gemini"]["generation_timeout_sec"] = 2
        clock = [0.0]
        page.wait_for_timeout.side_effect = lambda milliseconds: clock.__setitem__(0, clock[0] + milliseconds / 1000)
        error_text = "I encountered an error doing what you asked. Could you try again?"

        def evaluate(script):
            if script == JS_COUNT_BLOCKS:
                return 1
            if script == JS_COUNT_LAST:
                return 0
            if script == JS_LAST_TEXT:
                return error_text
            return 0

        page.evaluate.side_effect = evaluate
        stop = Mock()
        stop.count.return_value = 1
        stop.nth.return_value.is_visible.return_value = True
        page.locator.return_value = stop
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaisesRegex(GeminiError, "I encountered an error doing what you asked"):
                driver.wait_for_generation()

    def test_older_error_history_does_not_fail_a_successful_reply(self):
        driver = self.driver
        page = Mock()
        driver.page = page
        driver._baseline_blocks = 1
        driver._baseline_sources = ["old"]
        driver._dismiss_lightbox = Mock()
        clock = [0.0]
        page.wait_for_timeout.side_effect = lambda milliseconds: clock.__setitem__(0, clock[0] + milliseconds / 1000)

        def evaluate(script, *_):
            if script == JS_NEW_GENERATED:
                return ["new"]
            if script == JS_COUNT_BLOCKS:
                return 2
            if script == JS_COUNT_LAST:
                return 1
            if script == JS_LAST_TEXT:
                return "I encountered an error doing what you asked. Could you try again?"
            return 0

        page.evaluate.side_effect = evaluate
        stop = Mock()
        stop.count.return_value = 0
        page.locator.return_value = stop
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            driver.wait_for_generation()
        driver._dismiss_lightbox.assert_called_once()

    def test_attachment_mode_leaves_existing_browser_running_on_close(self):
        driver = self.driver
        driver._ctx = Mock()
        driver._attached_browser = Mock()
        driver.page = Mock()
        driver._pw = Mock()
        context, playwright = driver._ctx, driver._pw
        driver.close()
        context.close.assert_not_called()
        playwright.stop.assert_called_once()

    def test_launch_failure_stops_playwright(self):
        driver = self.driver
        engine = Mock()
        with patch("playwright.sync_api.sync_playwright") as factory, patch("src.browser.launch_gemini_context", side_effect=RuntimeError("attach failed")):
            factory.return_value.start.return_value = engine
            with self.assertRaisesRegex(RuntimeError, "attach failed"):
                driver.start()
        engine.stop.assert_called_once()

    def test_dedicated_image_singular_route_and_close_images_chip_recognized(self):
        driver = self.driver
        driver.page = Mock()
        driver.page.url = "https://gemini.google.com/image"
        self.assertTrue(driver._is_dedicated_images_page())
        self.assertTrue(driver._in_images_workflow())
        self.assertTrue(driver.ensure_image_model())

        driver.page.url = "https://gemini.google.com/app"
        driver._images_entry_mode = False
        def locator(sel):
            loc = Mock()
            loc.first.count.return_value = 1 if "close Images" in sel else 0
            loc.first.is_visible.return_value = "close Images" in sel
            return loc
        driver.page.locator.side_effect = locator
        self.assertTrue(driver._image_mode_active())

    def test_multi_account_images_routes_are_recognized(self):
        driver = self.driver
        driver.page = Mock()
        for url in ("https://gemini.google.com/u/1/images",
                    "https://gemini.google.com/u/0/image",
                    "https://gemini.google.com/u/12/images/"):
            driver.page.url = url
            self.assertTrue(driver._is_dedicated_images_page(), url)
        for url in ("https://gemini.google.com/u/1/app",
                    "https://gemini.google.com/u/1/images/extra",
                    "https://gemini.google.com/u/one/images"):
            driver.page.url = url
            self.assertFalse(driver._is_dedicated_images_page(), url)

    def test_pinned_account_mismatch_fails_before_generation(self):
        driver = self.driver
        driver.cfg.data.setdefault("gemini", {})["account_email"] = "right@example.com"
        driver.page = Mock()
        driver.page.evaluate.return_value = (
            "Google Account: Some Name (wrong@example.com), Google membership")
        with self.assertRaisesRegex(GeminiError, "signed in as wrong@example.com"):
            driver._assert_account()

        driver.page.evaluate.return_value = (
            "Google Account: Some Name (Right@Example.com), Google membership")
        driver._assert_account()

        driver.page.evaluate.return_value = ""
        with self.assertRaisesRegex(GeminiError, "Could not read the signed-in"):
            driver._assert_account()

    def _make_fake_tab_page(self, clock, payload_bytes, *, uncertain_send=False):
        import base64
        from src.gemini_web import JS_COLLECT_LAST, JS_COUNT_IMAGES, JS_UPLOAD_PREVIEWS
        page = Mock()
        page.url = "https://gemini.google.com/images"
        state = {"submitted": False, "text": "", "previews": 0}
        def goto(_url, **_kwargs):
            state.update(submitted=False, text="", previews=0)
        page.goto.side_effect = goto
        page.wait_for_timeout.side_effect = lambda ms: clock.__setitem__(0, clock[0] + ms / 1000)

        box = Mock()
        box.is_visible.return_value = True
        def fill(prompt, timeout=0):
            state["text"] = prompt
        box.fill.side_effect = fill
        box.evaluate.side_effect = (
            lambda script, timeout=0: True if "isContentEditable" in script else state["text"]
        )

        send_btn = Mock()
        send_btn.is_visible.return_value = True
        send_btn.is_enabled.return_value = True
        def click_send(timeout=0):
            if uncertain_send:
                raise TimeoutError("click timed out")
            state["submitted"] = True
        send_btn.click.side_effect = click_send

        file_input = Mock()
        file_input.set_input_files.side_effect = lambda files: state.__setitem__("previews", len(files))

        def evaluate(script, *_):
            if script in (JS_GENERATED_SOURCES, JS_NEW_GENERATED):
                return ["blob:https://gemini.google.com/1"] if state["submitted"] else []
            if script == JS_COUNT_BLOCKS:
                return 1 if state["submitted"] else 0
            if script == JS_USER_MESSAGES:
                return [state["text"]] if state["submitted"] else []
            if script == JS_UPLOAD_PREVIEWS:
                return state["previews"]
            if script == JS_UPLOAD_PENDING:
                return 0
            if script == JS_COLLECT_LAST:
                b64 = base64.b64encode(payload_bytes()).decode("ascii")
                return [{"src": "blob:https://gemini.google.com/1", "w": 750, "h": 1000, "b64": b64}]
            if script == JS_COUNT_LAST or script == JS_COUNT_IMAGES:
                return 1 if state["submitted"] else 0
            return 0

        page.evaluate.side_effect = evaluate

        def locator(sel):
            if "Stop" in sel or "model-response" in sel or "message-content" in sel:
                loc = Mock()
                loc.count.return_value = 0
                return loc
            if "file" in sel:
                loc = Mock()
                loc.count.return_value = 1
                loc.first = file_input
                return loc
            if "Send" in sel or "Submit" in sel or "submit" in sel or "gem-icon-button" in sel or ("xpath=" in sel and "span" in sel):
                loc = Mock()
                loc.count.return_value = 1
                loc.nth.return_value = send_btn
                return loc
            loc = Mock()
            loc.count.return_value = 1
            loc.first = box
            return loc

        page.locator.side_effect = locator
        page.frames = [page]
        return page, state

    def test_generate_parallel_opens_tabs_runs_concurrently_and_closes_extras(self):
        clock = [0.0]
        self.cfg.data["gemini"]["parallel_tabs"] = 4
        self.cfg.data["gemini"]["parallel_stagger_sec"] = [0, 0]
        colors = ["green", "yellow", "purple", "cyan"]
        pages = [self._make_fake_tab_page(clock, lambda c=c: picture(c))[0] for c in colors]
        driver = self.driver
        driver.page = pages[0]
        driver._ctx = Mock()
        driver._ctx.new_page.side_effect = pages[1:]
        tasks = [
            {"slot_id": f"0{i+1}_slot", "prompt": f"prompt {i}", "reference_images": [self.ref],
             "dest": self.root / f"out_{i}.png"}
            for i in range(4)
        ]
        completed = []
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            stats = driver.generate_parallel(
                tasks, parallel_tabs=4,
                on_slot_success=lambda sid, res: completed.append((sid, res["path"])),
            )
        self.assertEqual(stats, {"ok": 4, "failed": 0})
        self.assertEqual(len(completed), 4)
        for i in range(4):
            self.assertTrue((self.root / f"out_{i}.png").is_file())
        driver.page.close.assert_not_called()
        for extra_page in pages[1:]:
            extra_page.close.assert_called_once()

    def test_generate_parallel_returns_after_last_slot_when_browser_closes(self):
        """A closed tab must not turn a fully successful batch into a failure."""
        clock = [0.0]
        self.cfg.data["gemini"]["parallel_tabs"] = 2
        self.cfg.data["gemini"]["parallel_stagger_sec"] = [0, 0]
        pages = [self._make_fake_tab_page(clock, lambda c=c: picture(c))[0]
                 for c in ("green", "yellow")]
        driver = self.driver
        driver.page = pages[0]
        driver._ctx = Mock()
        driver._ctx.new_page.return_value = pages[1]
        outputs = [self.root / "closed_1.png", self.root / "closed_2.png"]

        def wait(ms):
            clock[0] += ms / 1000
            if all(path.is_file() for path in outputs):
                raise RuntimeError("Target page, context or browser has been closed")

        for page in pages:
            page.wait_for_timeout.side_effect = wait
        tasks = [
            {"slot_id": "01_slot", "prompt": "prompt 1", "reference_images": [self.ref],
             "dest": outputs[0]},
            {"slot_id": "02_slot", "prompt": "prompt 2", "reference_images": [self.ref],
             "dest": outputs[1]},
        ]
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            stats = driver.generate_parallel(tasks, parallel_tabs=2)
        self.assertEqual(stats, {"ok": 2, "failed": 0})
        for path in outputs:
            self.assertTrue(path.is_file())

    def test_generate_parallel_rejects_duplicate_without_resubmitting(self):
        clock = [0.0]
        self.cfg.data["gemini"]["parallel_tabs"] = 2
        self.cfg.data["gemini"]["parallel_stagger_sec"] = [0, 0]
        self.cfg.data["gemini"]["slot_retries"] = 1
        self.cfg.data["gemini"]["slot_retry_delay_sec"] = [0, 0]
        slot2_attempts = [0]
        def bytes_for_prompt(state):
            if "prompt 2" in state["text"]:
                slot2_attempts[0] += 1
                return picture("green") if slot2_attempts[0] == 1 else picture("orange")
            return picture("green")
        p0, s0 = self._make_fake_tab_page(clock, lambda: bytes_for_prompt(s0))
        p1, s1 = self._make_fake_tab_page(clock, lambda: bytes_for_prompt(s1))
        driver = self.driver
        driver.page = p0
        driver._ctx = Mock()
        driver._ctx.new_page.return_value = p1
        tasks = [
            {"slot_id": "01_slot", "prompt": "prompt 1", "reference_images": [self.ref], "dest": self.root / "s1.png"},
            {"slot_id": "02_slot", "prompt": "prompt 2", "reference_images": [self.ref], "dest": self.root / "s2.png"},
        ]
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            stats = driver.generate_parallel(tasks, parallel_tabs=2)
        self.assertEqual(stats, {"ok": 1, "failed": 1})
        self.assertEqual(slot2_attempts[0], 1)
        self.assertTrue((self.root / "s1.png").is_file())
        self.assertFalse((self.root / "s2.png").is_file())

    def test_generate_parallel_uncertain_submission_halts_unsubmitted_but_finishes_submitted(self):
        clock = [0.0]
        self.cfg.data["gemini"]["parallel_tabs"] = 3
        self.cfg.data["gemini"]["parallel_stagger_sec"] = [0, 0]
        p0, _ = self._make_fake_tab_page(clock, lambda: picture("green"))
        p1, _ = self._make_fake_tab_page(clock, lambda: picture("yellow"), uncertain_send=True)
        p2, s2 = self._make_fake_tab_page(clock, lambda: picture("purple"))
        driver = self.driver
        driver.page = p0
        driver._ctx = Mock()
        driver._ctx.new_page.side_effect = [p1, p2]
        tasks = [
            {"slot_id": "01_slot", "prompt": "prompt 1", "reference_images": [self.ref], "dest": self.root / "u1.png"},
            {"slot_id": "02_slot", "prompt": "prompt 2", "reference_images": [self.ref], "dest": self.root / "u2.png"},
            {"slot_id": "03_slot", "prompt": "prompt 3", "reference_images": [self.ref], "dest": self.root / "u3.png"},
        ]
        errors = []
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            stats = driver.generate_parallel(
                tasks, parallel_tabs=3,
                on_slot_error=lambda sid, exc, _att: errors.append((sid, str(exc))),
            )
        self.assertEqual(stats, {"ok": 1, "failed": 2})
        self.assertTrue((self.root / "u1.png").is_file())
        self.assertFalse((self.root / "u2.png").exists())
        self.assertFalse((self.root / "u3.png").exists())
        self.assertFalse(s2["submitted"])
        self.assertEqual({sid for sid, _ in errors}, {"02_slot", "03_slot"})

    def test_generate_parallel_uses_single_shared_cooldown_on_sorry_block(self):
        clock = [0.0]
        self.cfg.data["gemini"]["parallel_tabs"] = 2
        self.cfg.data["gemini"]["parallel_nav_stagger_sec"] = [0, 0]
        self.cfg.data["gemini"]["parallel_stagger_sec"] = [0, 0]
        self.cfg.data["gemini"]["block_wait_sec"] = 30
        self.cfg.data["gemini"]["slot_retries"] = 0
        blocked_tabs = [0, 1]
        p0, s0 = self._make_fake_tab_page(clock, lambda: picture("green"))
        p1, s1 = self._make_fake_tab_page(clock, lambda: picture("yellow"))
        def make_blocked_content(idx):
            def content():
                if idx in blocked_tabs:
                    blocked_tabs.remove(idx)
                    return "unusual traffic detected"
                return "ok"
            return content
        p0.content.side_effect = make_blocked_content(0)
        p1.content.side_effect = make_blocked_content(1)
        driver = self.driver
        driver.page = p0
        driver._ctx = Mock()
        driver._ctx.new_page.return_value = p1
        tasks = [
            {"slot_id": "01_slot", "prompt": "prompt 1", "reference_images": [self.ref], "dest": self.root / "b1.png"},
            {"slot_id": "02_slot", "prompt": "prompt 2", "reference_images": [self.ref], "dest": self.root / "b2.png"},
        ]
        with patch("src.gemini_web.time.monotonic", side_effect=lambda: clock[0]):
            stats = driver.generate_parallel(tasks, parallel_tabs=2)
        self.assertEqual(stats, {"ok": 2, "failed": 0})
        # Cooldown waited ~30s once, NOT 60s (2x30s)
        self.assertLess(clock[0], 50.0)
        self.assertTrue((self.root / "b1.png").is_file())
        self.assertTrue((self.root / "b2.png").is_file())


class SourceAndProfileTests(unittest.TestCase):
    def test_corrupt_download_is_rejected_and_old_gallery_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            previous = root / "base_images"
            previous.mkdir()
            (previous / "old.jpg").write_bytes(b"old")
            product = ProductData(asin="B0DEMO1234", image_urls=["https://m.media-amazon.com/test.jpg"])
            def invalid(_session, _url, path):
                path.write_bytes(b"corrupt" * 1000)
                return True
            with patch("src.downloader._fetch", side_effect=invalid):
                self.assertEqual(download_base_images(product, root, Config({})), [])
            self.assertTrue((previous / "old.jpg").exists())
            self.assertFalse((previous / "01.jpg").exists())

    def test_valid_refresh_replaces_stale_refs_and_encodes_real_jpeg(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            previous = root / "base_images"
            previous.mkdir()
            (previous / "99.jpg").write_bytes(b"stale")
            product = ProductData(asin="B0DEMO1234", image_urls=["https://m.media-amazon.com/test.png"])
            def valid(_session, _url, path):
                path.write_bytes(picture())
                return True
            with patch("src.downloader._fetch", side_effect=valid):
                paths = download_base_images(product, root, Config({}))
            self.assertEqual([path.name for path in paths], ["01.jpg"])
            self.assertFalse((previous / "99.jpg").exists())
            with Image.open(paths[0]) as image:
                self.assertEqual(image.format, "JPEG")

    def test_image_download_destination_requires_amazon_https(self):
        self.assertTrue(_allowed_image_url("https://m.media-amazon.com/images/I/example.jpg"))
        for url in ("http://127.0.0.1/image", "https://example.com/media-amazon.com/x", "https://m.media-amazon.com.evil.invalid/x", "file:///etc/passwd"):
            self.assertFalse(_allowed_image_url(url))

    def test_legacy_profile_preparation_does_not_recurse(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            profile = source / "Profile 2"
            profile.mkdir(parents=True)
            (profile / "Preferences").write_text("{}")
            (source / "Local State").write_text(json.dumps({"profile": {"info_cache": {"Profile 2": {"name": "My profile"}}}}))
            dest = root / "copy"
            config = Config({"browser": {"use_chrome_profile": True, "chrome_user_data_dir": str(source), "chrome_profile_name": "My profile", "user_data_dir": str(dest)}})
            self.assertEqual(ensure_chrome_profile(config), dest)
            self.assertTrue((dest / "Profile 2" / "Preferences").is_file())
            with patch("src.browser.copy_profile") as copy:
                self.assertEqual(ensure_chrome_profile(config), dest)
                copy.assert_not_called()

    def test_empty_attached_context_never_closes_users_browser(self):
        playwright = Mock()
        browser = Mock(contexts=[])
        playwright.chromium.connect_over_cdp.return_value = browser
        with self.assertRaisesRegex(RuntimeError, "no usable browser context"):
            launch_gemini_context(playwright, Config({"gemini": {"cdp_url": "http://127.0.0.1:9222"}}))
        browser.close.assert_not_called()

    def test_profile_refresh_removes_stale_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            (source / "Profile 2").mkdir(parents=True)
            (source / "Profile 2" / "Preferences").write_text("new account")
            dest = root / "copy"
            (dest / "Profile 2").mkdir(parents=True)
            (dest / "Profile 2" / "Cookies").write_text("old account")
            copy_profile(source, "Profile 2", dest)
            self.assertFalse((dest / "Profile 2" / "Cookies").exists())
            self.assertEqual((dest / "Profile 2" / "Preferences").read_text(), "new account")

    def test_locked_session_file_aborts_profile_refresh(self):
        import src.browser as browser_module

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            (source / "Profile 2").mkdir(parents=True)
            (source / "Profile 2" / "Cookies").write_text("new account")
            dest = root / "copy"
            dest.mkdir()
            (dest / "retained").write_text("previous copy")
            real_copy = browser_module._copy_file
            def copy_unlocked(src, target):
                return False if src.name == "Cookies" else real_copy(src, target)
            with patch("src.browser._copy_file", side_effect=copy_unlocked):
                with self.assertRaisesRegex(RuntimeError, "locked session files"):
                    copy_profile(source, "Profile 2", dest)
            self.assertEqual((dest / "retained").read_text(), "previous copy")


if __name__ == "__main__":
    unittest.main()

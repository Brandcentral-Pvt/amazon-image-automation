"""Playwright driver for image creation through a signed-in ChatGPT website session.

This driver does not use an OpenAI API key. It attaches to the operator's local
Chrome CDP session and automates the ChatGPT web UI. ChatGPT's DOM and image
availability can change; selectors are configurable and live operation must be
validated by the operator.
"""
from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

from .config import Config
from .utils import image_fingerprint


class ChatGPTError(RuntimeError):
    """A ChatGPT UI or image-generation operation failed."""


class ChatGPTSubmissionUncertain(ChatGPTError):
    """The request may have been accepted; retrying could make a duplicate image."""

    unsafe_to_retry = True


ASSISTANT_BLOCKS = r"""() => {
  const turns = Array.from(document.querySelectorAll(
    '[data-message-author-role="assistant"]'));
  return turns.filter(el => !el.closest('[data-message-author-role="user"]'));
}"""

COUNT_ASSISTANT = "() => document.querySelectorAll('[data-message-author-role=\"assistant\"]').length"
COUNT_USER = "() => document.querySelectorAll('[data-message-author-role=\"user\"]').length"
COLLECT_IMAGES = r"""async () => {
  const turns = Array.from(document.querySelectorAll('[data-message-author-role="assistant"]'));
  if (!turns.length) return [];
  const turn = turns[turns.length - 1];
  const imgs = Array.from(turn.querySelectorAll('img')).filter(img =>
    img.complete && img.naturalWidth >= 200 && img.naturalHeight >= 200);
  const out = [];
  for (const img of imgs) {
    const src = img.currentSrc || img.src || '';
    if (!src) continue;
    let b64 = '';
    try {
      const response = await fetch(src, {credentials: 'include'});
      if (response.ok) {
        const bytes = new Uint8Array(await response.arrayBuffer());
        let binary = '';
        for (let i = 0; i < bytes.length; i += 8192)
          binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
        b64 = btoa(binary);
      }
    } catch (_) {}
    out.push({src, b64, w: img.naturalWidth, h: img.naturalHeight});
  }
  return out;
}"""


class ChatGPTWeb:
    """One-request-at-a-time ChatGPT web driver implementing the pipeline contract."""

    supports_planning = True
    supports_parallel = False

    def __init__(self, cfg: Config, headless: bool = False):
        self.cfg, self.headless = cfg, headless
        self.page = None
        self._ctx = None
        self._pw = None
        self._attached_browser = None
        self._owned_page = False
        self._baseline_assistant = 0
        self._baseline_user = 0
        self._validator = None
        self._ref_hashes: set[str] = set()
        self._pending_files: list[Path] = []
        self._chooser_error = ""
        self._chooser_fired = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_exc):
        self.close()

    def _sel(self, name: str, default: str = "") -> str:
        return str(self.cfg.get(f"chatgpt.selectors.{name}", default) or default)

    def _url(self) -> str:
        return str(self.cfg.get("chatgpt.url", "https://chatgpt.com/") or "https://chatgpt.com/")

    def start(self) -> None:
        from playwright.sync_api import sync_playwright
        from .browser import launch_gemini_context

        self._pw = sync_playwright().start()
        try:
            # Reuse the already-authorized, loopback-only Chrome session. The
            # browser profile may have both Google and ChatGPT signed in.
            self._ctx, self._attached_browser = launch_gemini_context(
                self._pw, self.cfg, headless=self.headless)
            self.page = self._ctx.new_page()
            self._owned_page = True
            self.page.on("filechooser", self._on_filechooser)
            self.page.goto(self._url(), wait_until="domcontentloaded")
            self.page.wait_for_timeout(1800)
            if not self._editor_visible():
                raise ChatGPTError(
                    "ChatGPT's composer is unavailable. Sign in to chatgpt.com in the "
                    "same Chrome profile used by the local CDP session, then retry. "
                    "If the UI changed, update chatgpt.selectors.prompt_box."
                )
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        try:
            if self.page:
                try:
                    self.page.remove_listener("filechooser", self._on_filechooser)
                except Exception:
                    pass
                if self._owned_page:
                    try:
                        self.page.close()
                    except Exception:
                        pass
            # In CDP mode do not close the user's Chrome context or browser.
            if self._ctx and not self._attached_browser:
                self._ctx.close()
        finally:
            if self._pw:
                self._pw.stop()
            self.page = self._ctx = self._pw = self._attached_browser = None
            self._pending_files = []

    def _editor(self):
        for selector in (self._sel("prompt_box", '#prompt-textarea, [contenteditable="true"][data-placeholder]'),
                         '[contenteditable="true"][role="textbox"]', '#prompt-textarea'):
            try:
                loc = self.page.locator(selector).first
                if loc.count() and loc.is_visible(timeout=600):
                    return loc
            except Exception:
                continue
        return None

    def _editor_visible(self) -> bool:
        return self._editor() is not None

    def _on_filechooser(self, chooser) -> None:
        self._chooser_fired = True
        if self._pending_files:
            try:
                chooser.set_files([str(path) for path in self._pending_files])
            except Exception as exc:
                self._chooser_error = str(exc)

    def _new_chat(self) -> None:
        candidates = [self._sel("new_chat_button", 'a[aria-label*="New chat" i], button[aria-label*="New chat" i], [data-testid="create-new-chat-button"]'),
                      'a[href="/"]']
        for selector in candidates:
            try:
                loc = self.page.locator(selector).first
                if loc.count() and loc.is_visible(timeout=700):
                    loc.click(timeout=1500)
                    self.page.wait_for_timeout(350)
                    if self._editor_visible():
                        return
            except Exception:
                continue
        # Root is ChatGPT's new-chat surface. Do not reuse a possibly ambiguous
        # conversation when the new-chat control could not be found.
        self.page.goto(self._url(), wait_until="domcontentloaded")
        self.page.wait_for_timeout(800)
        if not self._editor_visible():
            raise ChatGPTError("Could not open a clean ChatGPT conversation")

    def _file_input(self):
        for selector in (self._sel("file_input", 'input[type="file"]'), 'input[type="file"]'):
            try:
                loc = self.page.locator(selector)
                if loc.count():
                    return loc.first
            except Exception:
                continue
        return None

    def _upload_images(self, paths: list[Path]) -> None:
        paths = [Path(path) for path in paths]
        limit = int(self.cfg.get("chatgpt.max_reference_images", 6))
        if not paths or len(paths) > limit:
            raise ChatGPTError(f"Expected 1 to {limit} reference images; got {len(paths)}")
        for path in paths:
            if not path.is_file():
                raise ChatGPTError(f"Reference image is missing: {path}")
            try:
                image_fingerprint(path)
            except Exception as exc:
                raise ChatGPTError(f"Reference image cannot be decoded: {path.name}") from exc

        self._pending_files, self._chooser_error = paths, ""
        self._chooser_fired = False
        upload = self._file_input()
        if upload is not None:
            try:
                upload.set_input_files([str(path) for path in paths], timeout=5000)
            except Exception:
                upload = None
        if upload is None:
            attach = self._sel("attach_button", 'button[aria-label*="Attach" i], button[aria-label*="Add files" i], button[data-testid*="composer-plus" i]')
            try:
                button = self.page.locator(attach).first
                if not button.count() or not button.is_visible(timeout=1500):
                    raise ChatGPTError("ChatGPT attachment control is unavailable")
                button.click(timeout=3000)
                self.page.wait_for_timeout(250)
                if not self._chooser_fired:
                    menu = self._sel("upload_menu_item", '[role="menuitem"]:has-text("Upload from computer"), [role="menuitem"]:has-text("Upload file"), button:has-text("Upload from computer")')
                    item = self.page.locator(menu).first
                    if item.count() and item.is_visible(timeout=1000):
                        item.click(timeout=1500)
                if not self._chooser_fired:
                    upload = self._file_input()
                    if upload is None:
                        raise ChatGPTError("ChatGPT did not expose a file upload control")
                    upload.set_input_files([str(path) for path in paths], timeout=5000)
            except ChatGPTError:
                raise
            except Exception as exc:
                raise ChatGPTError(f"Could not upload product references: {exc}") from exc

        # File inputs or visible composer thumbnails must confirm the exact set.
        deadline = time.monotonic() + float(self.cfg.get("chatgpt.upload_timeout_sec", 45))
        last_count = -1
        while time.monotonic() < deadline:
            if self._chooser_error:
                raise ChatGPTError(f"Reference upload failed: {self._chooser_error}")
            try:
                file_count = self.page.evaluate("""() => {
                  const form = document.querySelector('form');
                  const inputs = Array.from((form || document).querySelectorAll('input[type=file]'));
                  return inputs.reduce((n, input) => n + (input.files ? input.files.length : 0), 0);
                }""")
                thumbs = self.page.evaluate("""() => {
                  const form = document.querySelector('form');
                  if (!form) return 0;
                  return Array.from(form.querySelectorAll('img')).filter(img => {
                    const r = img.getBoundingClientRect();
                    return r.width >= 32 && r.height >= 32;
                  }).length;
                }""")
                pending = self.page.evaluate("""() => {
                  const form = document.querySelector('form') || document;
                  return form.querySelectorAll('[role=progressbar], [aria-label^="Uploading" i]').length;
                }""")
                last_count = int(file_count) if int(file_count) else int(thumbs)
                if last_count == len(paths) and int(pending) == 0:
                    self._pending_files = []
                    return
            except Exception:
                pass
            self.page.wait_for_timeout(350)
        self._pending_files = []
        raise ChatGPTError(f"Reference upload was not confirmed: expected {len(paths)}, observed {max(0, last_count)}")

    def _assistant_count(self) -> int:
        return int(self.page.evaluate(COUNT_ASSISTANT))

    def _user_count(self) -> int:
        return int(self.page.evaluate(COUNT_USER))

    def _stop_visible(self) -> bool:
        selector = self._sel("stop_button", 'button[aria-label*="Stop" i], button[data-testid*="stop" i]')
        try:
            loc = self.page.locator(selector)
            return any(loc.nth(i).is_visible(timeout=300) for i in range(loc.count()))
        except Exception:
            return False

    def _submit(self, prompt: str) -> None:
        if not prompt.strip():
            raise ChatGPTError("Cannot submit an empty prompt")
        editor = self._editor()
        if editor is None:
            raise ChatGPTError("ChatGPT prompt composer is unavailable")
        self._baseline_assistant, self._baseline_user = self._assistant_count(), self._user_count()
        try:
            editor.fill(prompt, timeout=5000)
        except Exception:
            editor.click()
            self.page.keyboard.insert_text(prompt)
        button = self._sel("send_button", 'button[data-testid="send-button"], button[aria-label*="Send" i]')
        try:
            send = self.page.locator(button).first
            if send.count() and send.is_visible(timeout=1000) and send.is_enabled():
                send.click(timeout=3000)
            else:
                editor.press("Enter", timeout=2000)
        except Exception as exc:
            raise ChatGPTSubmissionUncertain(f"ChatGPT submission outcome is uncertain: {exc}") from exc
        deadline = time.monotonic() + float(self.cfg.get("chatgpt.submit_timeout_sec", 20))
        while time.monotonic() < deadline:
            if self._user_count() > self._baseline_user:
                return
            self.page.wait_for_timeout(250)
        raise ChatGPTSubmissionUncertain("ChatGPT did not confirm the submitted message; automatic resend stopped")

    def _last_assistant_text(self) -> str:
        try:
            return str(self.page.evaluate("""() => {
              const nodes = Array.from(document.querySelectorAll('[data-message-author-role="assistant"]'));
              return nodes.length ? (nodes[nodes.length - 1].innerText || '').trim() : '';
            }"""))
        except Exception:
            return ""

    def _wait_text(self) -> str:
        deadline = time.monotonic() + float(self.cfg.get("chatgpt.planning_timeout_sec", 240))
        previous, stable = "", 0
        while time.monotonic() < deadline:
            if self._assistant_count() > self._baseline_assistant and not self._stop_visible():
                current = self._last_assistant_text()
                if current and current == previous:
                    stable += 1
                    if stable >= 3:
                        return current
                else:
                    stable, previous = 0, current
            else:
                stable, previous = 0, ""
            self.page.wait_for_timeout(900)
        raise ChatGPTError("ChatGPT did not return a complete prompt plan before timeout")

    def _collect_images(self) -> list[bytes]:
        try:
            values = self.page.evaluate(COLLECT_IMAGES) or []
        except Exception as exc:
            raise ChatGPTError(f"Could not read ChatGPT's generated image: {exc}") from exc
        result = []
        for item in values:
            raw = None
            if item.get("b64"):
                try:
                    raw = base64.b64decode(item["b64"], validate=True)
                except Exception:
                    raw = None
            if raw is None and item.get("src", "").startswith("http"):
                try:
                    response = self.page.request.get(item["src"], timeout=30000)
                    if response.ok:
                        raw = response.body()
                except Exception:
                    raw = None
            if raw:
                result.append(raw)
        return result

    def _wait_image(self) -> None:
        timeout = float(self.cfg.get("chatgpt.generation_timeout_sec", 300))
        deadline = time.monotonic() + timeout
        stable = 0
        while time.monotonic() < deadline:
            count = 0
            try:
                count = int(self.page.evaluate("""() => {
                  const nodes = Array.from(document.querySelectorAll('[data-message-author-role="assistant"]'));
                  if (nodes.length <= %d) return 0;
                  return Array.from(nodes[nodes.length - 1].querySelectorAll('img'))
                    .filter(img => img.complete && img.naturalWidth >= 200 && img.naturalHeight >= 200).length;
                }""" % self._baseline_assistant))
            except Exception:
                count = 0
            if count and not self._stop_visible():
                stable += 1
                if stable >= 3:
                    return
            else:
                stable = 0
            self.page.wait_for_timeout(1000)
        text = self._last_assistant_text()[:500]
        if self._assistant_count() > self._baseline_assistant and not self._stop_visible() and not self._collect_images():
            raise ChatGPTError("ChatGPT completed without a usable image" + (f": {text}" if text else ""))
        raise ChatGPTSubmissionUncertain("ChatGPT image generation completion is uncertain; automatic resend stopped")

    def _prepare_validator(self, refs: list[Path]):
        from .gemini_web import GeminiWeb
        if self._validator is None:
            self._validator = GeminiWeb(self.cfg)
        self._ref_hashes = {image_fingerprint(path) for path in refs}
        self._validator._ref_hashes = set(self._ref_hashes)
        return self._validator

    def set_completed_images(self, paths: list[Path]) -> None:
        self._prepare_validator([]).set_completed_images(paths)

    def begin_batch(self, reference_images: list[Path] | None = None) -> None:
        # ChatGPT uses an isolated conversation for each plan or image request.
        return None

    def restart_batch(self, reference_images: list[Path] | None = None) -> None:
        return None

    def plan_prompts(self, request: str, reference_images: list[Path]) -> str:
        self._new_chat()
        self._upload_images(reference_images)
        self._submit(request)
        return self._wait_text()

    def generate_image(self, prompt: str, reference_images: list[Path], dest: Path,
                       dry_run: bool = False, prompt_record: str | None = None) -> dict[str, Any]:
        if dry_run:
            return {"ok": True, "path": str(dest), "dry_run": True}
        validator = self._prepare_validator(reference_images)
        self._new_chat()
        self._upload_images(reference_images)
        self._submit(prompt)
        self._wait_image()
        images = self._collect_images()
        if not images:
            raise ChatGPTError("ChatGPT's latest response contained no downloadable image")
        # Only the newest assistant response is eligible; never accept a prior
        # conversation image as the result for this slot.
        errors = []
        for raw in images:
            try:
                digest = validator._save_candidate(raw, Path(dest))
                return {"ok": True, "path": str(dest), "sha256": digest}
            except Exception as exc:
                errors.append(str(exc))
        raise ChatGPTError("ChatGPT image failed validation: " + "; ".join(errors[:3]))

    def health_check(self) -> dict[str, Any]:
        healthy = self._editor_visible()
        return {"healthy": healthy, "missing": [] if healthy else ["prompt_box"],
                "checked": ["prompt_box"]}
